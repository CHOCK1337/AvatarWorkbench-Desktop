"""Checkpointed local wardrobe production. Only writes new candidates under Assets/AvatarWork."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html import escape
import json
from pathlib import Path
import re
import shutil
import time
import uuid

from . import mochi, mochi_bridge as bridge, workbench_service as wb
from .paths import (atomic_write_json, get_editor_dir, read_json_safe,
                    resolve_workbench_space, utc_now_iso)

STEPS = Path(__file__).parent / "studio_steps"
STAGES = {"assemble": "合并骨架与换装菜单", "repair": "三姿势检测与局部修正",
          "optimize": "预算优化与贴图流送", "verify": "NDMF 合并、回切与截图", "build": "SDK 本地构建"}


def prefab(project, file):
    project = Path(project).resolve()
    path = (project / file).resolve()
    if not path.is_relative_to(project/"Assets") or not path.is_file() or path.suffix.lower() != ".prefab":
        raise ValueError("请选择当前工程 Assets 内已有的 Prefab")
    return path.relative_to(project).as_posix()


def request(project, source, outfits, *, budget=320, triangles=0, optimize=True, repair=True, sdk=True):
    source = prefab(project, source)
    items = [{"file": prefab(project, r["file"]), "name": r["name"].strip()[:64]} for r in outfits]
    if not 1 <= len(items) <= 32 or any(not r["name"] for r in items):
        raise ValueError("需要 1 至 32 件带名称的衣装")
    if len({v["file"].casefold() for v in items} | {source.casefold()}) != len(items)+1:
        raise ValueError("本体与各件衣装不能重复")
    if not 0 <= budget <= 4096 or not 0 <= triangles <= 10000000:
        raise ValueError("预算超出范围")
    return dict(source=source, outfits=items, budget=int(budget), triangles=int(triangles),
                optimize=bool(optimize), repair=bool(repair), sdk=bool(sdk))


def from_receipt(project, entry, options, *, selected=None, order=None):
    space = resolve_workbench_space(str(project))
    result = read_json_safe(bridge.receipt_path(space, entry["id"]), {})
    steps = ((entry.get("assembly") or {}).get("fitting") or {}).get("steps", [])
    categories = {r["id"]:r.get("category") for r in entry.get("selected_resources", [])}
    items, sources, stamps, pending = [], set(), [], []
    for step in steps:
        if step["item"] == entry["assembly"].get("target_id") or categories.get(step["item"]) == "素体":
            continue
        choice = selected.get(step["item"]) if selected is not None else None
        if selected is not None and not choice:
            if step["mode"] != "保留":
                pending.append(step["selected"])
            continue
        if not choice and categories and categories.get(step["item"]) != "衣服":
            pending.append(step["selected"]+"（单独检查，不纳入互斥换装）")
            continue
        info = result.get("items", {}).get(step["item"], {})
        if (info.get("preview") and info.get("source") and info.get("output") and info.get("badMaterials") == 0
                and info.get("sourceStamp") and info.get("outputStamp")):
            sources.add((info["source"], info["sourceStamp"]))
            stamps.append(info["outputStamp"])
            items.append(dict(file=info["output"], name=choice["name"] if choice else Path(step["selected"]).stem))
        elif step["mode"] != "保留":
            pending.append(step["selected"])
    if selected is not None and len(items) != len(selected):
        raise ValueError("选款与有效试穿数量不一致")
    if len(sources) != 1 or not items:
        raise ValueError("没有可确认本体的试穿回执，请在自动装配中选择 Prefab")
    source, stamp = sources.pop()
    job = request(project, source, items, **options)
    if order:
        job.update(face=order["face"], nameplate=order["nameplate"])
    job.update(expected=[stamp, *stamps], pending=pending, origin=entry["id"])
    return job


def last(project):
    return read_json_safe(get_editor_dir(project)/"studio-last.json", {})


def _code(name):
    return (STEPS/(name+".cs.txt")).read_text("utf-8")


def _execute(link, space, code, surface=False):
    common = _code("common").replace("__LOCK__", bridge.cs(str(space/"user-editing.json")))
    if surface:
        common += _code("surface")
    if "new LocalShaderSettings(" in code:
        common += _code("local_shader")
    result = bridge.editor(link, "try{"+code+"\n}catch(Exception e){return new{problem=e.GetBaseException().Message};}",
                           common)
    if result.get("problem") or result.get("awbBusy"):
        raise ValueError(result.get("problem") or "Unity 正在忙，请稍后从断点继续")
    return result


def _stamps(link, space, files):
    array = ",".join(bridge.cs(f) for f in files)
    return _execute(link, space, "Guard();return new{stamps=new string[]{"+array+"}.Select(p=>Stamp(p)).ToArray()};")["stamps"]


def _step(link, space, report, name, code, guard):
    """A Unity command can finish after the MCP response deadline. Never resend it on timeout."""
    receipt = report/(name+".json")
    def read():
        result = json.loads(receipt.read_bytes())
        if result.get("problem"):
            receipt.rename(report/(name+"-failed-"+uuid.uuid4().hex+".json"))
            raise ValueError(result["problem"])
        return result
    if receipt.is_file():
        return read()
    command = """
    var outputFile=""" + bridge.cs(str(receipt)) + """;
    var busyFile=outputFile+".running";
    if(File.Exists(outputFile)||File.Exists(busyFile))return new{alreadySent=true};
    using(File.Open(busyFile,FileMode.CreateNew,FileAccess.Write)){}
    var serializer=Find("Newtonsoft.Json.JsonConvert").GetMethod("SerializeObject",new[]{typeof(object)});
    Func<object> perform=()=>{""" + code + _code(name) + """
    };
    object result;
    try{result=perform();}catch(Exception error){result=new{problem=error.GetBaseException().Message};}
    File.WriteAllText(outputFile+".part",(string)serializer.Invoke(null,new object[]{result}));
    File.Move(outputFile+".part",outputFile);
    File.Delete(busyFile);
    return result;"""
    try:
        if not Path(str(receipt)+".running").exists():
            result = _execute(link, space, command, name == "repair")
            if not result.get("alreadySent"):
                return result
    except (TimeoutError, ConnectionError):
        pass  # The command may still be running in Unity.
    except ValueError:
        if receipt.is_file():
            return read()
        raise
    deadline = time.monotonic()+240
    while not receipt.is_file():
        guard()
        if time.monotonic() > deadline:
            raise ValueError("未收到阶段回执，检查 Unity 后从断点继续")
        time.sleep(1)
    return read()


def _claim(space, session):
    with wb.operation_lock(space):
        lease = wb._lease_info(space)
        if lease["user_editing"] or lease["consumer_active"] and lease["consumer_session"] != session:
            raise ValueError("工作台已接管或有其他任务，保留当前进度")
        expiry = datetime.now(timezone.utc)+timedelta(minutes=4)
        atomic_write_json(space/"consumer.json", dict(active=True, busy=True, session=session, host="desktop",
                          expires_at=expiry.isoformat(), updated_at=utc_now_iso()))


def _release(space, session):
    with wb.operation_lock(space):
        current = read_json_safe(space/"consumer.json", {})
        if current.get("session") == session:
            current.update(active=False, busy=False, updated_at=utc_now_iso(), expires_at=utc_now_iso())
            atomic_write_json(space/"consumer.json", current)


def _retain_bundle(report, bundle, expected=None):
    # The SDK removes its previous temporary output on the next build.
    saved = report/"candidate.vrca"
    receipt = report/"bundle.json"
    if receipt.is_file():
        data = json.loads(receipt.read_bytes())
        if bundle not in (saved, Path(data["source"])) or (expected and expected != data["sha256"]):
            raise ValueError("本轮构建回执与候选不一致")
        expected = data["sha256"]
    if saved.is_file() and expected:
        if mochi.digest(saved) != expected:
            raise ValueError("保留的 SDK 包已被更换，请重新核对构建")
    else:
        if not bundle.is_file() or bundle.suffix.lower() != ".vrca" or not bundle.stat().st_size:
            raise ValueError("SDK 回执缺少本地 .vrca")
        digest = mochi.digest(bundle)
        if expected and digest != expected:
            raise ValueError("SDK 包已被更换，请重新核对构建")
        expected = digest
        if saved.exists():
            if mochi.digest(saved) != digest:
                raise ValueError("报告目录已有不同的 SDK 包，未覆盖")
        else:
            partial = report/("bundle-"+uuid.uuid4().hex+".part")
            try:
                shutil.copyfile(bundle, partial)
                if mochi.digest(partial) != digest:
                    raise ValueError("SDK 包在保存期间发生变化")
                partial.rename(saved)
            finally:
                partial.unlink(missing_ok=True)
        atomic_write_json(receipt, dict(source=str(bundle), sha256=expected))
    return {"path": str(saved), "size": saved.stat().st_size, "sha256": expected}


def _build(link, space, report, code, guard):
    marker, done = report/"sdk.start", report/"sdk.result"
    if not marker.exists() and not done.exists():
        for _ in range(8):
            guard()
            try:
                result = _execute(link, space, code+_code("build"))
            except (TimeoutError, ConnectionError):
                if marker.exists() or done.exists():
                    break
                raise
            if result.get("started"):
                break
            if not result.get("opening"):
                raise ValueError("SDK 未响应")
            time.sleep(2)
        if not marker.exists() and not done.exists():
            raise ValueError("SDK 未就绪，请检查当前账号与控制面板")
    deadline = time.monotonic()+900
    while not done.exists():
        guard()
        if time.monotonic()>deadline:
            raise ValueError("SDK 仍未返回，保留进行中的记录，未重复构建")
        time.sleep(2)
    result = done.read_text("utf-8-sig")
    if not result.startswith("OK "):
        raise ValueError(result[:480])
    guard()
    return _retain_bundle(report, Path(result[3:].strip()))


def _declarations(**values):
    terms = []
    for k, v in values.items():
        if isinstance(v, list):
            literal = "new string[]{" + ",".join(bridge.cs(x) for x in v) + "}"
        else:
            literal = bridge.cs(v)
        terms.append("var "+k+"="+literal+";")
    return "".join(terms)


def run(project, job, *, resume=False, cancelled=lambda: False, progress=lambda _: None,
        session=None, check=None):
    project = Path(project).resolve()
    space = resolve_workbench_space(str(project))
    owns_session = session is None
    session = session or "studio-"+uuid.uuid4().hex
    files = [job["source"]]+[s["file"] for s in job["outfits"]]
    if any(prefab(project, f) != f for f in files):
        raise ValueError("选中的文件不属于本工程")
    _claim(space, session)
    state = None
    external_guard = check
    def guard():
        if external_guard:
            external_guard()
        if cancelled() or resolve_workbench_space(str(project)) != space:
            raise ValueError("任务已暂停或绑定已变化")
        if not external_guard:
            _claim(space, session)
    def save():
        state["updated"] = utc_now_iso()
        atomic_write_json(report/"result.json", state)
        atomic_write_json(get_editor_dir(project)/"studio-last.json", state)
        write_report(state)
    try:
        guard()
        link = mochi.binding(project)
        old = last(project)
        if re.fullmatch("[0-9a-f]{32}", old.get("id", "")):
            previous_report = get_editor_dir(project)/"studio"/old["id"]
            marker = previous_report/"sdk.start"
            if marker.is_file() and not (previous_report/"sdk.result").exists():
                if old.get("sdk_pid") and old["sdk_pid"] != link["pid"]:
                    marker.rename(previous_report/("interrupted-"+str(time.time_ns())+".txt"))
                elif not resume:
                    raise ValueError("上次 SDK 构建尚未返回，请继续上次任务，不能重复构建")
        stamps = _stamps(link, space, files)
        if job.get("expected") and stamps != job["expected"]:
            raise ValueError("本体或衣装已在试穿后变化，请复核后重新试穿")
        if resume:
            if (not re.fullmatch("[0-9a-f]{32}", old.get("id", "")) or old.get("job") != job
                    or old.get("inputs") != stamps or old.get("space") != str(space)):
                raise ValueError("源文件、依赖、绑定或设置已变化，请新建一轮，旧候选保留")
            state = old
        else:
            state = dict(id=uuid.uuid4().hex, inputs=stamps, job=job, space=str(space), stages={})
        report = get_editor_dir(project)/"studio"/state["id"]
        report.mkdir(parents=True, exist_ok=True)
        state["report"] = str(report)
        key = "AWB_Outfit_"+state["id"][:10]
        source = job["source"]
        stages = state["stages"]
        for name, label in STAGES.items():
            if name == "build" and not job["sdk"]:
                continue
            guard()
            if name in stages:
                previous = stages[name]
                if previous.get("dest"):
                    source = previous["dest"]
                    if _stamps(link, space, [source]) != [previous["stamp"]]:
                        raise ValueError("候选或依赖已有修改，已停止重放，请保留手工版本并新建一轮")
                if name == "build":
                    stages[name] = _retain_bundle(report, Path(previous["path"]), previous["sha256"])
                progress("复用 · "+label)
                continue
            state.update(status="running", stage=name, error="")
            if name == "build":
                state["sdk_pid"] = link["pid"]
            save()
            progress(label)
            directory = "Assets/AvatarWork/Studio_"+key[-10:]+"_"+name+"_"+uuid.uuid4().hex[:6]
            count = len(stages.get("assemble", {}).get("accepted", []))
            code = _declarations(source=source, dir=directory, key=key, count=count, report=str(report),
                                 workSource=job["source"],
                                 repair=job["repair"], optimize=job["optimize"], stream=job["sdk"],
                                 budget=job["budget"]*1048576, files=files[1:],
                                 plateText=job.get("nameplate",""),
                                 faceShapes=[s["shape"] for s in job.get("face",[])],
                                 faceWeights=[str(s["weight"]) for s in job.get("face",[])],
                                 labels=[s["name"] for s in job["outfits"]])
            if name == "build":
                if _stamps(link,space,files) != stamps or _stamps(link,space,[source]) != [stages["optimize"]["stamp"]]:
                    raise ValueError("合并后依赖发生变化，未发起构建。请核对约束和候选。")
                result = _build(link, space, report, code, guard)
            else:
                result = _step(link, space, report, name, code, guard)
            if name=="verify" and (result["absent"] or result["issues"] or result.get("leaked")):
                state["failed_check"] = result
                if result.get("leaked"):
                    raise ValueError("换装后仍有其他衣装的挂件启用，已停止构建 · "+result["leaked"][0])
                raise ValueError("换装互斥、骨骼或材质未通过，保留检查结果")
            state.pop("failed_check", None)
            stages[name] = result
            if result.get("dest"):
                source = result["dest"]
                state["candidate"] = source
            save()
        check = stages["verify"]
        warnings = ["未装配 · "+v for v in job.get("pending", [])] + stages["assemble"]["skipped"]
        if stages["optimize"]["missing"]:
            warnings.append("工程没有 AAO，未自动合并网格")
        if not check["shots"]:
            warnings.append("缺少工作台预览组件，未生成截图")
        if check.get("trackedProxies", 0) < check.get("proxies", 0):
            warnings.append("部分挂件在合并后无法单独定位，请核对特效与道具开关")
        if job.get("nameplate"):
            pins = check.get("pins", [])
            if len(pins) != 4 or not all(pin.get("weights") for pin in pins):
                warnings.append("缺少铭牌开闭麦四状态或形态键数据")
            else:
                for a,b,label in [(0,1,"开麦说话"),(0,2,"静音切换")]:
                    def picture(pin):
                        return report / f"pin-{pin['silenced']}-{pin['volume']}.png"
                    left,right = picture(pins[a]),picture(pins[b])
                    if not left.exists() or not right.exists() or mochi.digest(left)==mochi.digest(right):
                        warnings.append("铭牌"+label+"未检出画面变化，请复核")
            warnings.append("静帧无法确认铭牌闪烁的时间效果，需复核")
        if job["triangles"] and check["after"]["triangles"] > job["triangles"]:
            warnings.append("超过三角面预算，保留原拓扑")
        if job["budget"] and check["after"]["textureBytes"] > job["budget"]*1048576:
            warnings.append("编辑器估算纹理仍超预算，保留受保护贴图")
        if stages["repair"]["remaining"] or any(r.get("review") for r in stages["repair"]["rows"]):
            warnings.append("存在近表面风险点或无法映射的衣片，请对照截图复核")
        state.update(status="review" if warnings else "complete", warnings=warnings, error="")
        save()
        return state
    except Exception as e:
        if state is not None and "report" in state:
            state.update(status="paused", error=str(e)[:600])
            save()
        raise
    finally:
        if owns_session:
            _release(space, session)


def summary(state):
    stages = state.get("stages", {})
    lines = []
    if "assemble" in stages:
        a = stages["assemble"]
        lines.append(f"已装配 {len(a['accepted'])} 件 · 换装参数 {a['key']}")
    if "repair" in stages:
        r = stages["repair"]
        lines.append(f"三姿势近表面风险采样 {r['prior']} → {r['remaining']} · 局部修正 {r['accepted']} 片")
    if "optimize" in stages:
        o = stages["optimize"]
        aao = o["version"] if o["added"] or o["already"] else "未启用"
        lines.append(f"AAO {aao} · 独立贴图 {o['copied']} 张，其中缩小 {o['scaled']} 张")
    if "verify" in stages:
        v = stages["verify"]
        b, a = v["before"], v["after"]
        lines += [f"换装检查 {len(v['seq'])} 步 · 参数 {v['bitCount']} bit · 截图 {len(v['shots'])} 张",
                  f"蒙皮 {b['skins']} → {a['skins']} · 材质槽 {b['slots']} → {a['slots']} · 三角面 {a['triangles']:,}",
                  f"合并后纹理估算 {a['textureBytes']/1048576:.1f} MiB · PhysBone {a['physBones']} 个"]
        if v.get("proxies"):
            lines.append(f"跨层级挂件追踪 {v['trackedProxies']}/{v['proxies']} · 残留 {len(v['leaked'])} 条")
    if "build" in stages:
        lines.append(f"本地 SDK 构建 {stages['build']['size']/1048576:.2f} MiB")
    if state.get("error"):
        lines.append(state["error"])
    lines.extend(str(w) for w in state.get("warnings", []))
    return "\n".join(lines)


def write_report(state):
    report = Path(state["report"])
    stages = state["stages"]
    check = stages.get("verify", state.get("failed_check", {}))
    status = {"review": "待复核", "complete": "本地流程完成", "paused": "已暂停", "running": "进行中"}[state["status"]]
    html = ["""<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
    <title>自动装配 · 本地验收</title><style>
    body{max-width:1020px;margin:40px auto;padding:0 18px;background:#faf8f5;color:#252739;font:16px/1.7 "Microsoft YaHei",sans-serif}
    h1{font-size:30px}h2{font-size:19px;margin-top:28px}small{color:#6258a7;font-weight:bold}
    section{background:white;border:1px solid #e8e3df;border-radius:16px;padding:18px 22px;overflow-wrap:anywhere}
    img{width:49%;border-radius:10px}article{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,415px),1fr));gap:14px}
    table{font-size:14px;width:100%;border-collapse:collapse}td,th{text-align:left;border-bottom:1px solid #eee;padding:6px}
    pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}b{color:#8b4322}</style>
    <small>AVATAR WORKBENCH　/　本地候选</small>""",
    f"<h1>{escape(Path(state['job']['source']).stem)} · {status}</h1>",
    f"<section><b>{escape(STAGES[state['stage']])}</b><pre>{escape(summary(state))}</pre>",
    f"工程内候选　{escape(state.get('candidate','等待生成'))}<br>",
    f"纹理预算　{state['job']['budget'] or '不限'} MiB　·　本地 SDK　{'开启' if state['job']['sdk'] else '关闭'}"]
    if "build" in stages:
        html.append(f"<p>{escape(stages['build']['path'])}<br>SHA-256　{escape(stages['build']['sha256'])}</p>")
    if "assemble" in stages:
        a = stages["assemble"]
        html.append("<details><summary>查看换装联动</summary>原装切换时隐藏　"+
                    escape("、".join(a.get("hidden", [])) or "没有识别到原装衣片")+
                    "<br>脚部形态键　"+escape("、".join(a.get("feet", [])) or "未改动")+"</details>")
    if state.get("failed_check"):
        html.append("<pre>"+escape(str(check.get("issues"))+" / "+str(check.get("absent")))+"</pre>")
    html.append("</section>")
    if check.get("shots"):
        html.append("<h2>同一机位 · 换装与回切</h2>截图使用参考骨架姿势，保留 FX 的可见性和形态键。菜单序列　"+" → ".join(map(str, check["seq"]))+"<article>")
        for i, name in enumerate(check["names"]):
            html.append(f"<div><h3>{i}　{escape(name)}</h3>")
            for yaw in (0,165):
                file = f"look-{i}-{yaw}.png"
                if (report/file).is_file():
                    html.append(f'<a href="{file}"><img src="{file}" alt="角度 {yaw}"></a> ')
            feet = f"feet-{i}.png"
            if (report/feet).is_file():
                html.append(f'<a href="{feet}"><img src="{feet}" alt="鞋履近景"></a>')
            html.append("</div>")
        html.append("</article>")
        if check.get("pins"):
            html.append("<h2>铭牌 · 编辑器四状态采样</h2><article>")
            for pin in check["pins"]:
                file = f"pin-{int(pin['silenced'])}-{int(pin['volume'])}.png"
                label = ("闭麦" if pin["silenced"] else "开麦")+" · Voice "+str(int(pin["volume"]))
                html.append(f'<div><h3>{label}</h3><a href="{file}"><img src="{file}" alt="{label}"></a></div>')
            html.append("</article>")
    if "repair" in stages:
        html.append("<h2>衣片复查</h2><section>按静止、屈肘、屈膝分别计数。同一处可能被多次采到，深层穿插仍需目检。"
                    "<table><tr><th>衣片</th><th>初检</th><th>复检</th><th>移动顶点</th></tr>")
        for row in stages["repair"]["rows"]:
            if row.get("review") or sum(row.get("before", [])) or sum(row.get("after", [])):
                html.append("<tr>"+"".join("<td>"+escape(str(row.get(k,"待查")))+"</td>"
                              for k in ("path","before","after","vertices"))+"</tr>")
        html.append("</table></section>")
    html.append("<p>本地编辑器检查。PhysBone 为组件计数，未验证动态表现。未进游戏、未上传。</p></html>")
    (report/"summary.html").write_text("\n".join(html), encoding="utf-8")
