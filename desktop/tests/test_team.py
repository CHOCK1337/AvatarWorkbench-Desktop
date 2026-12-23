"""Interrupted models, in-flight conversions and SDK failure evidence."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services import antigravity_session as policy, team, studio, mochi_bridge as bridge, paths


class TeamTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.p = Path(temp.name)
        self.plan = dict(fid="f"*32, target="A", link=dict(project=str(self.p),instance="unity"),
                         outfits=[dict(prefab="coat.prefab",item="one",source="A"),dict(prefab="hat.prefab",item="two",source="B")])
        self.row = dict(id=self.plan["fid"],host="antigravity",message="铭牌写小花",
                        selected_resources=[dict(id="one",name="coat",category="衣服"),dict(id="two",name="hat",category="配饰")],
                        assembly=dict(fitting=dict(team=True,steps=[dict(item=k,mode="官方",selected=k) for k in ("one","two")])))
        self.order = dict(choices=[dict(index=0,name="A"),dict(index=1,name="B")],
                          nameplate="小花",face=[dict(shape="eye_big",weight=8)])
        self.features = dict(shapes=["eye_big"],plate=True)
        self.selected = team._validate(self.order,self.plan,self.features,self.row)

    def test_worker_dies_neon_not_reprompted_and_restart_uses_orders(self):
        direction = {"model":team.LEADER,"conversation":"a","response":"由我指挥"}
        result = {"model":team.WORKER,"conversation":"b","response":json.dumps(self.order)}
        state = {}
        event = Mock()
        args = (["agy"],self.p,state,self.row,self.plan,self.features,lambda:None,event)
        with patch.object(team.time,"sleep"), patch.object(team,"_invoke",side_effect=[
                direction,ConnectionError("closed"),result]) as cli:
            self.assertEqual(self.selected,team._assign(*args))
            self.assertEqual(self.selected,team._assign(*args))
            self.assertEqual(cli.call_count,3)
            self.assertEqual(cli.call_args_list[1].args[2],cli.call_args_list[2].args[2])
            self.assertIn(direction["response"],cli.call_args_list[2].args[2])
            self.assertFalse(any("执行步骤" in c.args[2] for c in cli.call_args_list))
            self.assertTrue(any("自动恢复" in c.args[0] for c in event.call_args_list))

    def test_interrupted_worker_output_is_not_cached(self):
        state = {}
        leader = dict(model=team.LEADER, conversation="n", response="指令")
        worker = dict(model=team.WORKER, conversation="h", response=json.dumps(self.order))
        with patch.object(team.time,"sleep"), patch.object(team,"_invoke",side_effect=[
                leader,dict(worker,response='{"choices":['),worker]) as cli:
            selected=team._assign(["agy"],self.p,state,self.row,self.plan,self.features,lambda:None,Mock())
        self.assertEqual(self.selected,selected)
        self.assertEqual(state["Helium"],worker)
        self.assertEqual([call.args[1] for call in cli.call_args_list],[team.LEADER,team.WORKER,team.WORKER])

    def test_wrong_source_or_unknown_write_is_refused(self):
        for fields in (dict(nameplate="其他"),dict(choices=self.order["choices"][:1]),
                       dict(choices=[self.order["choices"][0]]*2),
                       dict(face=[dict(shape="eye_big",weight=101)]),
                       dict(face=[dict(shape="not_found",weight=15)]),dict(command="write")):
            with self.assertRaises(ValueError):
                team._validate(dict(self.order,**fields),self.plan,self.features,self.row)

    def test_interrupted_convert_reconciles_receipts_without_second_start(self):
        result = dict(preview="p",output="o",source="s",sourceStamp="hash",outputStamp="stamp",badMaterials=0)
        bridge.record(self.p,self.plan,0,result)
        state = {"sent":[]}
        args = (self.plan,self.p,"session",self.selected,state,lambda:None,Mock())
        with patch.object(team.time,"sleep"), patch.object(bridge,"call",side_effect=[dict(status="Not started"),ConnectionResetError(),
                dict(output="ok"),dict(result,preview="p2",output="o2")]) as cli:
            team._convert(*args)
            team._convert(*args)
            self.assertEqual([c.args[2] for c in cli.call_args_list],
                             ["conversion_status","convert_outfit","conversion_status","try_on"])
        for file in ["coat","hat","source"]:
            path = self.p/"Assets"/(file+".prefab")
            path.parent.mkdir(exist_ok=True)
            path.touch()
        for i,name in enumerate(["coat","hat"]):
            bridge.record(self.p,self.plan,i,dict(result,source="Assets/source.prefab",output=f"Assets/{name}.prefab"))
        with patch.object(studio,"resolve_workbench_space",return_value=self.p):
            job=studio.from_receipt(self.p,self.row,{},selected=self.selected,order=self.order)
            self.assertEqual([c["name"] for c in job["outfits"]],["A","B"])
            self.assertEqual(job["nameplate"],"小花")

    def test_failed_sdk_keeps_marker_despite_stale_bundle(self):
        (self.p/"sdk.start").touch()
        (self.p/"fake.vrca").write_bytes(b"bundle")
        (self.p/"sdk.result").write_text("ERROR Streaming Mip Maps",encoding="utf8")
        with patch.object(studio,"_execute") as cli:
            for _ in range(2):
                with self.assertRaisesRegex(ValueError,"Streaming"):
                    studio._build({},self.p,self.p,"",lambda:None)
            cli.assert_not_called()
            self.assertTrue((self.p/"sdk.start").exists())

    def test_recovered_stage_never_executes_twice(self):
        paths.atomic_write_json(self.p/"repair.json",{"accepted":2})
        with patch.object(studio,"_execute") as cli:
            self.assertEqual(studio._step({},self.p,self.p,"repair","",lambda:None),{"accepted":2})
            cli.assert_not_called()

    def test_query_permissions_and_internal_tool_errors(self):
        def allow(name, **args):
            return policy.routine_query(dict(name=name,rawInput=args),self.p,self.plan["fid"],self.plan)
        self.assertTrue(allow("mcp_awb_unity_list_unity_instances",comment="list",toolSummary="check"))
        self.assertTrue(allow("mcp_awb_workbench_workbench_status",toolSummary="read"))
        self.assertTrue(allow("mcp_awb_unity_get_logs",instance="unity",types=["Error","Exception"],count=50))
        self.assertFalse(allow("mcp_awb_unity_get_logs",instance="other",count=1))
        self.assertFalse(allow("mcp_awb_unity_execute_editor_command",toolSummary="read",code="x"))
        self.assertFalse(allow("mcp_awb_workbench_feedback_read",include_addressed=True))
        self.assertFalse(allow("mcp_awb_workbench_workbench_status",toolSummary={"code":1}))
        failure = dict(status="completed",content=[dict(content=dict(text='{"executionSuccess":false}'))])
        self.assertTrue(policy.failed_result(failure))
        self.assertFalse(policy.failed_result({"status":"completed","rawOutput":{"executionSuccess":True}}))

    def test_only_optional_vendor_prompt_is_recognized(self):
        from services.unity_dialogs import _known_update
        fields={("Button",1):"&Open download page", ("Button",2):"&Later",
                ("Edit",1019):"A new version of MochiFitter is available.\nCurrent version: 65\n"
                               "Latest version: 77\nPlease download the latest version from the page below.\n"
                               "https://yamirin.booth.pm/"}
        title="Update Available"
        self.assertTrue(_known_update(title,fields))
        for key,value in [(("Button",2),"&Allow"),(("Edit",1019),"Save Changes"),(("Button",3),"Cancel")]:
            self.assertFalse(_known_update(title,{**fields,key:value}))
        self.assertFalse(_known_update("Locking Materials",fields))

    def test_busy_before_ack_and_release_are_bound_to_the_same_lease(self):
        self.row["status"]="waiting_antigravity"
        feedback=self.p/"feedback"/(self.row["id"]+".json")
        paths.atomic_write_json(feedback,self.row)
        owner="antigravity-"+"a"*32
        studio._claim(self.p,owner)
        self.assertFalse(policy.mark_busy(self.p,self.row,"antigravity-"+"b"*32))
        self.assertTrue(policy.mark_busy(self.p,self.row,owner))
        current=json.loads(feedback.read_bytes())
        self.assertEqual(current["status"],"processing_feedback")
        self.assertTrue(policy.release_ended(self.p,self.row["id"],owner))
        self.assertFalse(policy.release_ended(self.p,self.row["id"],owner))

    def test_compiler_commit_pressure_is_transient(self):
        link=dict(project=str(self.p),instance="test",pid=15,port=7000)
        info=dict(server="UnityMCP",instanceId="test",projectPath=str(self.p),pid=15)
        raw=dict(executionSuccess=False,errorDetails={"message":"Error running mono.exe: 页面文件太小"})
        with patch.object(bridge,"request",side_effect=[info,raw]):
            with self.assertRaisesRegex(TimeoutError,"内存不足"):
                bridge.editor(link,"return true;")
