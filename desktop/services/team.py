"""Neon directs Helium. Only the validated local work order can drive Unity."""
from __future__ import annotations

import hashlib
import http.client
import json
import math
from pathlib import Path
import re
import subprocess
import time
import uuid

from . import antigravity_session as policy, mochi, mochi_bridge as bridge, studio, workbench_service as wb
from .paths import (atomic_write_json, get_editor_dir, read_json_safe, resolve_binding,
                    resolve_workbench_space, utc_now_iso)

LEADER = "gemini-pro-orchestrator-neon"
WORKER = "gemini-helium"
TRANSIENT = (TimeoutError, ConnectionError, http.client.HTTPException)


def _object(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


TEXT = {"type": "string"}
ORDER = _object(choices={"type": "array", "items": _object(index={"type": "integer"}, name=TEXT)},
                nameplate=TEXT, face={"type": "array", "items": _object(shape=TEXT, weight={"type": "number"})})


def _fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def enabled(row):
    return row.get("host") == "antigravity" and ((row.get("assembly") or {}).get("fitting") or {}).get("team") is True


def _validate(order, plan, features, row):
    if not isinstance(order, dict) or set(order) != set(ORDER["properties"]):
        raise ValueError("Helium 没有返回可执行的本地工单")
    choices = order["choices"]
    if not isinstance(choices, list) or not choices:
        raise ValueError("没有选定衣装")
    items = set()
    for choice in choices:
        if not isinstance(choice, dict) or set(choice) != {"index", "name"}:
            raise ValueError("工单选款格式无效")
        i = choice.get("index")
        if type(i) != int or not 0 <= i < len(plan["outfits"]):
            raise ValueError("款式超出本单范围")
        item = plan["outfits"][i]["item"]
        if item in items or not isinstance(choice.get("name"), str) or not 0 < len(choice["name"].strip()) <= 64:
            raise ValueError("同件重复选款或菜单名无效")
        items.add(item)
    required = {s["item"] for s in row["assembly"]["fitting"]["steps"] if s["mode"] == "官方"}
    if items != required:
        raise ValueError("工单与官方路线未一一对应，保留原单")
    plate = order["nameplate"]
    if not isinstance(plate, str) or len(plate) > 16 or plate not in row["message"] or (plate and not features["plate"]):
        raise ValueError("铭牌文字与原需求或当前挂件不匹配")
    if not isinstance(order["face"], list):
        raise ValueError("面部设置格式无效")
    names = set()
    for entry in order["face"]:
        if not isinstance(entry, dict) or set(entry) != {"shape","weight"}:
            raise ValueError("面部通道格式无效")
        shape, weight = entry.get("shape"), entry.get("weight")
        if (shape not in features["shapes"] or shape in names or type(weight) not in (int, float)
                or not math.isfinite(weight) or not 0 <= weight <= 100):
            raise ValueError("面部设置不在当前副本的可编辑范围")
        names.add(shape)
    return {plan["outfits"][c["index"]]["item"]: c for c in choices}


def _features(plan):
    data = bridge.editor(plan["link"], r"""
    var scene=SceneManager.GetActiveScene();
    var roots=scene.GetRootGameObjects().Where(r=>r.GetComponents<Component>()
        .Any(c=>c && c.GetType().Name=="VRCAvatarDescriptor")).ToArray();
    if(!scene.path.StartsWith("Assets/AvatarWork/")||roots.Length!=1)
        throw new Exception("请先保存并打开唯一的工作副本");
    var root=roots[0];
    if(!PrefabUtility.IsPartOfPrefabInstance(root)||PrefabUtility.HasPrefabInstanceAnyOverrides(root,false))
        throw new Exception("角色副本有未应用的修改，请先核对");
    var candidates=root.GetComponentsInChildren<SkinnedMeshRenderer>(true)
        .Where(r=>r.sharedMesh&&Enumerable.Range(0,r.sharedMesh.blendShapeCount)
          .Any(i=>r.sharedMesh.GetBlendShapeName(i).StartsWith("eye_"))).ToArray();
    var face=candidates.Length==1?candidates[0]:null;
    var shapes=face?Enumerable.Range(0,face.sharedMesh.blendShapeCount)
        .Select(i=>face.sharedMesh.GetBlendShapeName(i)).Where(s=>System.Text.RegularExpressions.Regex.IsMatch(s,
        @"^(eye|brow|mouth|cheek|eyebrow|mayu|kuchi)_")&&!s.EndsWith(".L")&&!s.EndsWith(".R")).ToArray():new string[0];
    var file=PrefabUtility.GetPrefabAssetPathOfNearestInstanceRoot(root);
    if(!file.StartsWith("Assets/AvatarWork/"))throw new Exception("需要可编辑的本体副本");
    return new{source=file,hash=AssetDatabase.GetAssetDependencyHash(file).ToString(),shapes,
        plate=root.GetComponentsInChildren<Renderer>(true).Count(r=>r.name=="NamePlate_Pin")==1};
    """)
    if data.get("awbBusy"):
        raise TimeoutError("Unity 正在导入")
    return data


def _invoke(command, model, prompt, folder, guard, event, schema=None, conversation=""):
    args = [*command, "--model", model, "--no-server", "--disable-slash-commands", "--output-format",
            "stream-json", "--print-timeout", "240s"]
    if model == WORKER:
        args.extend(["--effort", "xhigh"])
    if schema:
        args.extend(["--json-schema", json.dumps(schema, separators=(",", ":"))])
    if conversation:
        args.extend(["--conversation", conversation])
    with subprocess.Popen([*args, "--print", prompt], cwd=folder, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        try:
            event("启动 "+model, pid=proc.pid)
            deadline = time.monotonic()+265
            while True:
                try:
                    stdout, stderr = proc.communicate(timeout=2)
                    break
                except subprocess.TimeoutExpired:
                    guard()
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Antigravity 响应超时")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    guard()
    init, final = {}, {}
    for line in stdout.splitlines():
        if not line.startswith(b"{"):
            continue
        try:
            msg = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ConnectionError(f"{model} 输出流被截断") from exc
        if msg.get("event") == "init":
            init = msg
        elif msg.get("event") == "result":
            final = msg["result"]
    actual = init.get("init", {}).get("model")
    response = final.get("response")
    if proc.returncode or final.get("status") != "SUCCESS" or not response:
        error = stderr.decode("utf-8","replace") or str(final.get("error",""))
        if "bind:" in error and "127.0.0.1" in error:
            raise ConnectionError("Antigravity 本机监听端口暂时不可用")
        if any(key in error.lower() for key in ("unauthenticated","login required","quota exceeded")):
            raise ValueError("请核对 Antigravity 登录状态和模型额度")
        raise ConnectionError(f"{model} 退出码 {proc.returncode}，未收到有效结果")
    if actual not in ({WORKER, WORKER+"-xhigh"} if model == WORKER else {model}):
        raise ValueError("Antigravity 返回的模型不一致 "+str(actual))
    cid = final.get("conversation_id") or init.get("conversation_id")
    if not cid or (conversation and conversation != cid):
        raise ValueError("会话标识不匹配")
    return dict(model=actual, conversation=cid, response=response, input=prompt, time=utc_now_iso(),
                requested_effort="xhigh" if model == WORKER else "default")


def _decode_order(raw):
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip()))
    except json.JSONDecodeError as exc:
        raise ConnectionError("Helium 工单输出不完整") from exc


def _assign(command, folder, state, row, plan, features, guard, event):
    def ask(role, model, prompt, schema=None):
        if role in state:
            return state[role]["response"]
        for attempt in range(7):
            guard()
            try:
                result = _invoke(command, model, prompt, folder, guard, event, schema)
                # A truncated response must never become a permanent checkpoint.
                if model == WORKER:
                    _validate(_decode_order(result["response"]), plan, features, row)
                state[role] = result
                event(role+" 已返回", model=state[role]["model"], conversation=state[role]["conversation"])
                return state[role]["response"]
            except TRANSIENT as exc:
                limit = 6 if "监听端口" in str(exc) else 2
                if attempt >= limit:
                    raise ValueError(f"{role} 重试结束，已保存进度 · {exc}") from exc
                event(f"{role} 中断，自动恢复 {attempt+1}/{limit} · {exc}", reason=str(exc))
                time.sleep(min(8, 2**(attempt+1)))
    resources = {s["id"]: s["name"] for s in row["selected_resources"]}
    catalog = {}
    for i, v in enumerate(plan["outfits"]):
        catalog.setdefault(resources[v["item"]], []).append([i, v["source"], Path(v["prefab"]).stem])
    inputs = json.dumps(dict(目标=row["message"], 本体=plan["target"], 素材=list(resources.values()),
                             款式=catalog, 面部=features["shapes"], 已有铭牌=features["plate"]), ensure_ascii=False)
    direction = ask("Neon", LEADER, "你是指挥者 Neon。只输出给 Helium 的任务指令，将原样转交。"
                    "两位仅通过工作台工单操作，禁用外部工具。\n"+inputs)
    raw = ask("Helium", WORKER, "你是执行者 Helium。你的工单将由工作台实际执行，禁用外部工具。"
              "仅返回符合工单格式的 JSON。\nNeon 指令\n"+direction+"\n原单\n"+inputs, ORDER)
    order = _decode_order(raw)
    selected = _validate(order, plan, features, row)
    state["order"] = order
    event("工单核对通过")
    return selected



def _convert(plan, space, session, selected, state, guard, event):
    for number, (item, choice) in enumerate(selected.items(), 1):
        guard()
        i = choice["index"]
        label = f"{number}/{len(selected)} · {choice['name']}"
        receipt = read_json_safe(bridge.receipt_path(space, plan["fid"]), {}).get("items", {}).get(item, {})
        if receipt.get("preview"):
            if not (receipt["prefab"] == plan["outfits"][i]["prefab"] and receipt.get("outputStamp")
                    and receipt.get("sourceStamp") and receipt.get("badMaterials") == 0):
                raise ValueError(label+" · 试穿回执冲突")
            event("复用试穿 "+label)
            continue
        args = dict(index=i, session=session)
        deadline = time.monotonic()+540
        event("核对转换 "+label)
        while True:
            guard()
            result = bridge.call(plan, space, "conversion_status", args)
            if result.get("status") == "Not started" and item not in state["sent"]:
                guard()
                state["sent"].append(item)
                event("发起转换 "+label)
                try:
                    result = bridge.call(plan, space, "convert_outfit", args)
                except TRANSIENT as exc:
                    # A dropped acknowledgement is not a rejected operation. The
                    # vendor process can still be transferring weights at peak RAM.
                    event("转换回执中断，保持原任务，仅查询进度 "+label, reason=str(exc)[:180])
                    time.sleep(5)
                    continue
            bridge.record(space, plan, i, result)
            if result.get("output"):
                break
            if not result.get("running") or time.monotonic() > deadline:
                raise ValueError(label+" · 无法确认转换，未重发 "+str(result.get("status"))[:140])
            event("转换中 "+label+" · "+str(result.get("status",""))[:80])
            time.sleep(2)
        guard()
        event("试穿 "+label)
        preview = bridge.call(plan, space, "try_on", args)
        bridge.record(space, plan, i, preview)
        if not preview.get("preview") or preview.get("badMaterials") != 0:
            raise ValueError(label+" · 试穿存在异常，已保留输出")
        event("已保存试穿 "+label, preview=preview["preview"])


def directory(project, fid):
    if not re.fullmatch("[0-9a-f]{32}", fid):
        raise ValueError("无效任务")
    return get_editor_dir(project)/"team"/fid


def run(project, entry, plan, command, *, cancelled=lambda: False, progress=lambda _: None):
    project = Path(project).resolve()
    space = resolve_workbench_space(str(project))
    row = policy.verify(project, entry)
    if not (enabled(row) and plan and plan["fid"] == row["id"] and plan["outfits"] and
            plan.get("studio") and Path(plan["link"]["project"]).resolve() == project):
        raise ValueError("双模型托管需要本单的官方适配清单和自动装配")
    folder = directory(project, row["id"])
    folder.mkdir(parents=True, exist_ok=True)
    file = folder/"state.json"
    feedback = space/"feedback"/(row["id"]+".json")
    session = "antigravity-"+uuid.uuid4().hex
    ident = policy.identity(row)
    binding = _fingerprint([ident, plan["target"], plan["outfits"]])
    state = json.loads(file.read_bytes()) if file.exists() else dict(binding=binding, events=[], sent=[])
    if state.get("binding") != binding:
        raise ValueError("需求、素材或可用款式已变更，未重放旧工单")

    def guard():
        current = read_json_safe(feedback, {})
        task = read_json_safe(resolve_binding(str(project)), {})
        if (cancelled() or resolve_workbench_space(str(project)) != space or ident != policy.identity(current)
                or current.get("status") not in policy.OPEN_STATUSES or current.get("stale_relative_to_current")
                or (row.get("task_id") and row["task_id"] != (task.get("task_id") or task.get("id")))
                or row.get("task_revision") is not None and row["task_revision"] != task.get("revision")):
            raise ValueError("任务已暂停、切换或需求发生变化")
        studio._claim(space, session)
        from .unity_dialogs import defer_update
        if defer_update(project, plan["link"]):
            event("已推迟本工程的 MochiFitter 可选更新，保留原版本")

    def event(message, *, status="processing_feedback", **detail):
        stamp = utc_now_iso()
        state["events"].append(dict(time=stamp, message=message, **detail))
        state.update(status=status, updated=stamp)
        atomic_write_json(file, state)
        with wb.operation_lock(space):
            current = read_json_safe(feedback, {})
            lease = wb._lease_info(space)
            if (lease["consumer_session"] == session and not lease["user_editing"]
                    and policy.identity(current) == ident and current.get("status") in policy.OPEN_STATUSES):
                current.update(consumer_session=session, execution_started=True, status=status, reply=message, updated_at=stamp)
                atomic_write_json(feedback, current)
        progress(message)

    try:
        guard()
        event("已接单 · Neon 指挥 Helium")
        for attempt in range(3):
            try:
                guard()
                try:
                    plan["link"] = mochi.binding(project)
                except ValueError as exc:
                    if "没有唯一在线" not in str(exc):
                        raise
                    raise ConnectionError("暂时无法唯一定位当前工程的 Unity MCP") from exc
                features = _features(plan)
                if state.setdefault("source", features) != features:
                    raise ValueError("本体或可编辑通道已变化，请复核原工单")
                selected = _assign(command, folder, state, row, plan, features, guard, event)
                _convert(plan, space, session, selected, state, guard, event)
                guard()
                options = row["assembly"]["fitting"]["studio"]
                job = studio.from_receipt(project, row, options, selected=selected, order=state["order"])
                if job["source"] != features["source"] or _features(plan) != features:
                    raise ValueError("本体已改变，保留试穿结果")
                old = studio.last(project)
                resume = old.get("job", {}).get("origin") == row["id"]
                if not resume and state.get("studio"):
                    raise ValueError("当前装配轮次已切换，保留旧候选")
                state["studio"] = True
                event("恢复已有装配" if resume else "开始本地装配")
                result = studio.run(project, job, resume=resume, progress=event, session=session,
                                    cancelled=cancelled, check=guard)
                guard()
                state["report"] = result["report"]
                ok = result["status"] == "complete"
                event(("本地完成" if ok else "本地流程结束 · 待复核")+"\n"+studio.summary(result),
                      status="addressed" if ok else "waiting_user")
                return result
            except TRANSIENT as exc:
                if attempt == 2:
                    raise
                event(f"连接中断，核对断点后恢复 {attempt+1}/2", reason=str(exc)[:240])
                time.sleep(3*(attempt+1))
    except Exception as exc:
        event("已暂停 · "+str(exc)[:500], status="waiting_user")
        raise
    finally:
        studio._release(space, session)
