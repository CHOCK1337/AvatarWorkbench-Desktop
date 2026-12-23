"""Standalone stdio helper for the desktop's current, frozen local conversion plan."""
from datetime import datetime, timezone
import hashlib
import time
import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile


def receipt_path(space, fid):
    if not re.fullmatch("[0-9a-f]{32}", fid):
        raise ValueError("无效的适配任务编号")
    return space / "fit-results" / (fid + ".json")


def record(space, plan, index=None, result=None):
    """Keep evidence separate from the frozen request. It never authorizes a write."""
    path = receipt_path(space, plan["fid"])
    try:
        data = json.loads(path.read_bytes())
    except FileNotFoundError:
        data = {"items": {}}
    if index is None:
        data["notes"] = plan["log"]
        data["prepared"] = sorted({o["item"] for o in plan["outfits"]})
    else:
        item = plan["outfits"][index]
        if result.get("preview"):
            phase = "试穿已保存 · 材质待复核" if result.get("badMaterials") else "试穿已保存 · 待目检"
        elif result.get("reviewExisting"):
            phase = "已有试穿 · 待复核"
        elif result.get("output"):
            phase = "已转换 · 待试穿"
        elif result.get("running"):
            phase = "转换中"
        elif result.get("status") == "Not started":
            return
        else:
            phase = "待复核"
        old = data["items"].get(item["item"], {})
        if old.get("preview") and old["prefab"] == item["prefab"] and not result.get("preview") and (
                result.get("reviewExisting") == old["preview"] or
                (result.get("output") and (not old.get("output") or result["output"] == old["output"]))):
            return
        data["items"][item["item"]] = dict(phase=phase, prefab=item["prefab"],
            source=result.get("source"), sourceStamp=result.get("sourceStamp"), outputStamp=result.get("outputStamp"),
            badMaterials=result.get("badMaterials"),
            output=result.get("output") or result.get("reviewExisting"), preview=result.get("preview"))
    data["updated"] = datetime.now(timezone.utc).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as tmp:
        json.dump(data, tmp, ensure_ascii=False)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def request(port, command=None):
    conn = http.client.HTTPConnection("localhost", port, timeout=120 if command else 4)
    try:
        if command is None:
            conn.request("GET", "/")
        else:
            body = json.dumps(dict(type="executeEditorCommand", data={"code": command},
                                   comment="Avatar Workbench · MochiFitter"))
            conn.request("POST", "/", body, {"Content-Type": "application/json"})
        reply = conn.getresponse()
        if reply.status != 200:
            raise OSError("Unity MCP HTTP " + str(reply.status))
        return json.loads(reply.read())
    finally:
        conn.close()


def cs(value):
    return json.dumps(value, ensure_ascii=False)


def editor(binding, body, helpers=""):
    info = request(binding["port"])
    if (info.get("server") != "UnityMCP" or info.get("instanceId") != binding["instance"]
            or Path(info["projectPath"]).resolve() != Path(binding["project"]).resolve()
            or info["pid"] != binding["pid"]):
        raise ValueError("Unity 工程或进程发生变化，请重新核对")
    assets = (Path(binding["project"]) / "Assets").as_posix()
    code = """using System;using System.Linq;using System.IO;using System.Reflection;
using System.Collections;using UnityEditor;using UnityEngine;using UnityEngine.SceneManagement;
public class EditorCommand {
 const BindingFlags flags=BindingFlags.Instance|BindingFlags.NonPublic|BindingFlags.Public;
 static object Get(object o,string k){return o.GetType().GetField(k,flags).GetValue(o);}
 static void Set(object o,string k,object v){o.GetType().GetField(k,flags).SetValue(o,v);}
 static void Run(object o,string k){o.GetType().GetMethod(k,flags).Invoke(o,null);}
 public static object Execute(){
 if (!string.Equals(Application.dataPath,""" + cs(assets) + """,StringComparison.OrdinalIgnoreCase))
     throw new Exception("Unity project changed");
 if(EditorApplication.isPlayingOrWillChangePlaymode||EditorApplication.isCompiling||EditorApplication.isUpdating)
     return new {awbBusy=true};
 """ + body + "\n}}"
    if helpers:
        code = code[:-1] + helpers + "\n}"
    raw = request(binding["port"], code)
    problem = str((raw.get("errorDetails") or {}).get("message", ""))
    if (not raw.get("executionSuccess") and "mono.exe" in problem.lower()
            and any(s in problem.lower() for s in ("页面文件太小","paging file is too small","1455"))):
        raise TimeoutError("Windows 可用提交内存不足，等待转换器释放内存后再查询")
    if (raw.get("errorDetails") or {}).get("type") == "TimeoutException" and not raw.get("executionSuccess"):
        reason = str(raw["errorDetails"].get("message",""))
        if "loop has not ticked" in reason:
            raise TimeoutError("Unity MCP 在线，但编辑器主线程未响应，请检查是否有模态窗口")
        raise TimeoutError("Unity 正忙，未收到执行结果")
    if not raw.get("executionSuccess") or raw.get("errors"):
        raise ValueError("Unity 执行失败 " + str(raw.get("errorDetails") or raw.get("errors") or raw)[:550])
    return raw["result"]


def check_lease(space, session):
    lease = json.loads((space/"consumer.json").read_bytes())
    expires = datetime.fromisoformat(lease["expires_at"])
    if ((space/"user-editing.json").exists() or not re.fullmatch("antigravity-[0-9a-f]{32}", session)
            or lease.get("session") != session or not lease.get("busy") or not lease.get("active")
            or expires <= datetime.now(timezone.utc)):
        raise ValueError("请检查操作权和当前 consumer_session，写入需要 busy")


def convert(plan, index, start):
    outfit = plan["outfits"][index]
    suffix = plan["fid"][:12] + "_" + outfit["guid"][:16]
    folder = "AWB_" + suffix
    # Bind the exact two vendor config files before starting the official two-stage conversion.
    body = ("var path=" + cs(outfit["prefab"]) + ";var guid=" + cs(outfit["guid"]) +
            ";var folder=" + cs(folder) + ";var target=" + cs(plan["target"]) +
            ";var from=" + cs(outfit["reverse"]) + ";var to=" + cs(outfit["forward"]) +
            ";var start=" + str(start).lower() + ";") + r"""
    if(AssetDatabase.AssetPathToGUID(path)!=guid)throw new Exception("Prefab changed");
    var root="Assets/OutfitRetargetingSystem/"+folder;
    var type=AppDomain.CurrentDomain.GetAssemblies().Select(a=>a.GetType("OutfitRetargetingSystem"))
        .First(t=>t!=null);
    var all=Resources.FindObjectsOfTypeAll(type);
    var w=all.SingleOrDefault(x=>x.name==folder);
    if(!w && start && !Directory.Exists(root)){
        if(all.Any(x=>(bool)Get(x,"isProcessing")))throw new Exception("MochiFitter busy");
        var cloth=AssetDatabase.LoadAssetAtPath<GameObject>(path);
        if(!cloth||!cloth.GetComponentsInChildren<SkinnedMeshRenderer>(true).Any(r=>r.sharedMesh))
            throw new Exception("No garment mesh");
        w=ScriptableObject.CreateInstance(type);w.hideFlags=HideFlags.HideAndDontSave;w.name=folder;
        try {
            var names=(IList)Get(w,"targetAvatarNames");
            int dest=Enumerable.Range(0,names.Count).Single(i=>string.Equals((string)names[i],target,StringComparison.OrdinalIgnoreCase));
            Set(w,"selectedTargetAvatarIndex",dest);Set(w,"selectedTargetAvatarName",names[dest]);
            Run(w,"UpdateSourceAvatarNames");
            var choices=((IEnumerable)Get(w,"availableConversions")).Cast<object>()
              .Where(c=>string.Equals((string)Get(c,"targetAvatarName"),target,StringComparison.OrdinalIgnoreCase)
                && string.Equals(Path.GetFileName((string)Get(c,"templateStage1Config")),from,StringComparison.OrdinalIgnoreCase)
                && string.Equals(Path.GetFileName((string)Get(c,"templateStage2Config")),to,StringComparison.OrdinalIgnoreCase)).ToArray();
            if(choices.Length!=1)throw new Exception("Expected one verified official conversion, found "+choices.Length);
            var sources=(IList)Get(w,"sourceAvatarNamesForTarget");
            var selected=(string)Get(choices[0],"displayName");
            int src=Enumerable.Range(0,sources.Count).Single(i=>(string)sources[i]==selected);
            Set(w,"selectedSourceAvatarIndex",src);Set(w,"selectedSourceAvatarName",selected);
            Run(w,"UpdateConfigFromSelection");
            Set(w,"targetPrefab",cloth);Set(w,"outputFolderName",folder);
            // 65r otherwise opens a modal Success window on the Unity main thread.
            var dialogs=type.GetField("suppressResultDialogs",BindingFlags.Public|BindingFlags.NonPublic|BindingFlags.Static);
            if(dialogs==null||dialogs.FieldType!=typeof(bool))throw new Exception("No batch result option");
            object prior=dialogs.GetValue(null);
            EditorApplication.CallbackFunction restore=null;
            restore=()=>{
                if(w && (bool)Get(w,"isProcessing"))return;
                EditorApplication.update-=restore;
                dialogs.SetValue(null,prior);
            };
            dialogs.SetValue(null,true);
            EditorApplication.update+=restore;
            try{Run(w,"ExecuteBlenderScript");}
            catch{restore();throw;}
        }catch{if(!(bool)Get(w,"isProcessing"))UnityEngine.Object.DestroyImmediate(w);throw;}
    }
    if(!w)return new{status=Directory.Exists(root)?"Existing output requires review":"Not started",root};
    var status=(string)Get(w,"processingStatus");
    var running=(bool)Get(w,"isProcessing");
    var log=((IEnumerable)Get(w,"processingLog")).Cast<object>().Select(x=>x.ToString()).ToArray();
    var completed=!running && status=="Completed!"
        && (string)Get(w,"outputFolderName")==folder
        && AssetDatabase.GetAssetPath((UnityEngine.Object)Get(w,"targetPrefab"))==path;
    var outputs=completed && Directory.Exists(root)?Directory.GetFiles(root,"finalized_*.prefab")
        .Select(p=>p.Replace((char)92,'/')).ToArray():new string[0];
    var result=outputs.Length==1?AssetDatabase.LoadAssetAtPath<GameObject>(outputs[0]):null;
    var meshPaths=result?result.GetComponentsInChildren<SkinnedMeshRenderer>(true).Where(r=>r.sharedMesh)
        .Select(r=>AssetDatabase.GetAssetPath(r.sharedMesh))
        .Where(p=>p.StartsWith(root+"/retargeted_",StringComparison.Ordinal)).ToArray():new string[0];
    bool confirmed=log.Any(s=>s.Contains("2/2"));
    // 65r's hidden window may defer detailed lines until the next conversion.
    // Only use the log named by this result and bound to its actual mesh.
    if(!confirmed && completed && meshPaths.Length>0){
        var last=log.LastOrDefault(s=>s.Contains("Log saved to: "));
        if(last!=null){
            var file=last.Substring(last.LastIndexOf("Log saved to: ",StringComparison.Ordinal)+14).Trim();
            var dir=Path.Combine(Directory.GetParent(Application.dataPath).FullName,"BlenderLogs");
            if(Path.GetDirectoryName(file)==dir && Path.GetFileName(file).StartsWith("blender_log_")
                && Path.GetExtension(file)==".txt" && File.Exists(file)){
                var lines=File.ReadAllLines(file).Select(l=>l.Replace((char)92,'/').Replace("//","/")).ToArray();
                var configs=lines.Where(l=>l.StartsWith("Config: ")).Select(l=>Path.GetFileName(l.Substring(8))).ToArray();
                var expected=new[]{from,to}.Select(c=>Path.GetFileNameWithoutExtension(c)+"_temp.json");
                confirmed=configs.SequenceEqual(expected) && lines.Any(l=>l.Trim()=="成功: 2/2 ペア")
                    && meshPaths.Distinct().All(p=>lines.Contains("出力: "+Path.GetFullPath(p).Replace((char)92,'/')));
            }
        }
    }
    int meshes=confirmed?meshPaths.Length:0;
    return new{running,status,root,from,to,meshes,output=meshes>0?outputs[0]:null,
        pendingImport=completed && outputs.Length<=1 && meshes==0,
        tail=running?null:log.Reverse().Take(4).Reverse().ToArray()};
    """
    return editor(plan["link"], body)



def preview(plan, index, output):
    # Never apply or save the author's scene. Only accept a unique saved workbench copy.
    dest = "Assets/AvatarWork/" + output["root"].split("/")[-1] + "_Preview.prefab"
    config = Path(plan["link"]["project"])/"Assets/OutfitRetargetingSystem/Editor"
    outfit = plan["outfits"][index]
    target_data = outfit.get("target_data")
    if target_data is None:
        target_data = json.loads((config/outfit["forward"]).read_bytes())["baseAvatarDataPath"]
    file = (config/target_data).resolve()
    if not file.is_relative_to(config.resolve()):
        raise ValueError("目标配置指向工程外")
    avatar = json.loads(file.read_bytes())
    if avatar["name"].casefold() != plan["target"].casefold():
        raise ValueError("目标本体变化，请重新核对")
    return editor(plan["link"], "var folder=" + cs(output["root"].split("/")[-1]) +
        ";var dest=" + cs(dest) + ";var filename=" + cs(output["output"]) +
        ";var meshName=" + cs(avatar["meshName"]) + ";var baseDir=" +
        cs(str(Path(avatar["defaultFBXPath"]).parent).replace("\\", "/")) + ";" + r"""
    if(File.Exists(dest))return new{reviewExisting=dest};
    // 65r reports Completed before its own deferred constraint pass. In a
    // background editor the callback can sit queued until a window opens.
    // Only settle the exact pending callback for this saved output, once.
    var tasks=EditorApplication.delayCall;
    if(tasks!=null){
        var vendor=AppDomain.CurrentDomain.GetAssemblies().Select(a=>a.GetType("OutfitRetargetingSystem")).Single(t=>t!=null);
        foreach(EditorApplication.CallbackFunction callback in tasks.GetInvocationList()){
            if(callback.Method.DeclaringType==null||callback.Method.DeclaringType.DeclaringType!=vendor||
               !callback.Method.Name.StartsWith("<CreateCombinedPrefab>")||callback.Target==null)continue;
            var owner=callback.Target.GetType().GetField("<>4__this",flags);
            var window=owner==null?null:owner.GetValue(callback.Target) as UnityEngine.Object;
            if(!window||window.name!=folder)continue;
            var field=callback.Target.GetType().GetField("newPrefab",flags);
            var savedAsset=field==null?null:field.GetValue(callback.Target) as GameObject;
            if(!savedAsset||AssetDatabase.GetAssetPath(savedAsset)!=filename||
                (bool)Get(window,"isProcessing")||(string)Get(window,"outputFolderName")!=folder)
                throw new Exception("待恢复的约束与本次转换目标不一致");
            EditorApplication.delayCall-=callback;
            callback();
            AssetDatabase.SaveAssetIfDirty(savedAsset);
        }
    }
    var scene=SceneManager.GetActiveScene();
    if(!scene.path.StartsWith("Assets/AvatarWork/"))throw new Exception("Save the workbench scene first");
    var roots=scene.GetRootGameObjects().Where(r=>r.GetComponents<Component>()
        .Any(c=>c && c.GetType().Name=="VRCAvatarDescriptor")).ToArray();
    if(roots.Length!=1)throw new Exception("No unique workbench avatar");
    if(PrefabUtility.HasPrefabInstanceAnyOverrides(roots[0],false))throw new Exception("Unsaved avatar overrides");
    var original=PrefabUtility.GetPrefabAssetPathOfNearestInstanceRoot(roots[0]);
    if(string.IsNullOrEmpty(original)||!original.StartsWith("Assets/AvatarWork/"))
        throw new Exception("No editable copy");
    var root=PrefabUtility.LoadPrefabContents(original);
    try{
        var matches=root.GetComponentsInChildren<SkinnedMeshRenderer>(true).Where(r=>r.sharedMesh
            && (r.name==meshName||r.sharedMesh.name==meshName)
            && AssetDatabase.GetAssetPath(r.sharedMesh).StartsWith(baseDir+"/",StringComparison.OrdinalIgnoreCase));
        if(matches.Count()!=1)throw new Exception("Profile body mismatch");
        var part=(GameObject)PrefabUtility.InstantiatePrefab(AssetDatabase.LoadAssetAtPath<GameObject>(filename),root.transform);
        if(part.GetComponentsInChildren<Component>(true).Any(c=>!c||c.GetType().Name=="VRCAvatarDescriptor"))
            throw new Exception("Missing script or nested avatar");
        Func<bool> merged=()=>part.GetComponentsInChildren<Component>(true)
            .Any(c=>c && c.GetType().Name=="ModularAvatarMergeArmature");
        if(!merged()){
            var t=AppDomain.CurrentDomain.GetAssemblies().Select(a=>a.GetType("nadena.dev.modular_avatar.core.editor.SetupOutfit")).First(x=>x!=null);
            t.GetMethod("SetupOutfitUI",BindingFlags.Static|BindingFlags.Public).Invoke(null,new object[]{part});
        }
        if(!merged())throw new Exception("No merge armature; review needed");
        var smrs=part.GetComponentsInChildren<SkinnedMeshRenderer>(true);
        int missing=0,unusedSlots=0;
        foreach(var smr in smrs){
            if(!smr.sharedMesh)throw new Exception("No mesh on "+smr.name);
            var bones=smr.bones;
            int bindCount=smr.sharedMesh.bindposes.Length;
            // Vendor exports may reserve null entries. Only positive influences reference a slot.
            var weighted=smr.sharedMesh.GetAllBoneWeights().ToArray().Where(a=>a.weight>0)
                .Select(a=>a.boneIndex).Distinct().ToArray();
            missing+=weighted.Count(i=>i<0||i>=bindCount||i>=bones.Length||!bones[i]);
            unusedSlots+=bones.Count(b=>!b);
        }
        int badMaterials=smrs.Sum(r=>r.sharedMaterials.Count(m=>!m||!m.shader||m.shader.name=="Hidden/InternalErrorShader"));
        if(missing>0)throw new Exception("Missing bones "+missing);
        var saved=PrefabUtility.SaveAsPrefabAsset(root,dest);
        if(!saved)throw new Exception("Preview not saved");
        Func<string,string> stamp=p=>AssetDatabase.AssetPathToGUID(p)+":"+AssetDatabase.GetAssetDependencyHash(p).ToString();
        return new {preview=dest,source=original,output=filename,sourceStamp=stamp(original),outputStamp=stamp(filename),
            renderers=smrs.Length,missing,unusedSlots,badMaterials,visual="NOT_RUN"};
    }finally{PrefabUtility.UnloadPrefabContents(root);}
    """)

def call(plan, space, name, args):
    if name == "list_outfits" and not args:
        return {"target": plan["target"], "notes": plan["log"], "choices": [
            dict(index=i, item=o.get("item"), source=o["source"], prefab=o["prefab"])
            for i, o in enumerate(plan["outfits"])]}
    if (name not in ("convert_outfit", "conversion_status", "try_on") or set(args) != {"index", "session"}
            or type(args["index"]) is not int or not 0 <= args["index"] < len(plan["outfits"])):
        raise ValueError("选择本次清单的衣装编号")
    check_lease(space, args["session"])
    def status():
        try:
            result = convert(plan, args["index"], False)
            if not result.get("awbBusy"):
                return result
        except (TimeoutError, ConnectionError, http.client.HTTPException):
            pass  # The editor may be importing the generated meshes. Only retry reads.
        return {"running": True, "status": "Unity 正在导入或暂时无响应，请继续查询"}
    result = convert(plan, args["index"], True) if name == "convert_outfit" else status()
    if name == "conversion_status":
        deadline = time.monotonic() + 20
        while result.get("running") and time.monotonic() < deadline:
            time.sleep(4)
            check_lease(space, args["session"])
            result = status()
    # 65r can finish before AssetDatabase binds the retargeted meshes. Re-read
    # only a verified conversion, never re-launch it or guess between Prefabs.
    if result.get("pendingImport"):
        for delay in (1, 2, 4):
            time.sleep(delay)
            check_lease(space, args["session"])
            result = status()
            if not result.get("pendingImport") and not result.get("running"):
                break
        if result.get("pendingImport"):
            result = dict(result, status="转换已结束，Unity 尚未确认输出网格，请复查导入结果")
    if name == "try_on":
        if not result.get("output"):
            raise ValueError("没有完成并唯一定位的官方输出")
        check_lease(space, args["session"])
        return preview(plan, args["index"], result)
    return result


def serve(plan, space):
    tools = []
    for name, desc in [
            ("list_outfits", "List this request's pre-verified source garment prefab choices and target."),
            ("try_on", "Create one isolated try-on Prefab from the exact completed output and saved workbench copy. Does not switch outfits or modify source."),
            ("convert_outfit", "Start one official MochiFitter job by index under a busy lease. Never overwrite outputs."),
            ("conversion_status", "Wait up to 20 s for the specified official job. Repeat while running.")]:
        props = {} if name == "list_outfits" else {
            "index": {"type": "integer", "minimum": 0},
            "session": {"type": "string", "description": "consumer_session from workbench_status"}}
        tools.append(dict(name=name, description=desc, inputSchema=dict(
            type="object", properties=props, required=list(props), additionalProperties=False)))
    for line in sys.stdin.buffer:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        response = {"jsonrpc": "2.0", "id": msg["id"]}
        method, params = msg["method"], msg.get("params", {})
        if method == "initialize":
            response["result"] = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                                  "serverInfo": {"name": "awb-mochi", "version": "1.0"}}
        elif method == "tools/list":
            response["result"] = {"tools": tools}
        elif method == "tools/call":
            try:
                info = call(plan, space, params["name"], params.get("arguments", {}))
                if params["name"] != "list_outfits" and not info.get("awbBusy"):
                    record(space, plan, params["arguments"]["index"], info)
                response["result"] = {"content": [{"type": "text", "text": json.dumps(info, ensure_ascii=False)}]}
            except (KeyError, ValueError, TypeError, OSError, http.client.HTTPException) as exc:
                response["result"] = {"isError": True, "content": [{"type": "text", "text": str(exc)[:650]}]}
        elif method == "ping":
            response["result"] = {}
        else:
            response["error"] = {"code": -32601, "message": "Unsupported method"}
        print(json.dumps(response), flush=True)


if __name__ == "__main__":
    payload = Path(sys.argv[1]).read_bytes()
    if hashlib.sha256(payload).hexdigest() != sys.argv[2]:
        raise ValueError("MochiFitter 任务清单已变化")
    serve(json.loads(payload), Path(sys.argv[3]))
