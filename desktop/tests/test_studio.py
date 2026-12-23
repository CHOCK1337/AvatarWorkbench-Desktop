"""Guardrails for visual try-on handoff, interrupted jobs, and SDK receipts."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services import studio, mochi_bridge as bridge, workbench_service as wb, paths


class StudioTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        env = patch.dict(os.environ, AW_STORAGE_ROOT=str(self.root/"data"),
                         AW_DESKTOP_DATA_ROOT=str(self.root/"app"))
        env.start()
        self.addCleanup(env.stop)
        self.p = self.root/"project"
        (self.p/"Assets").mkdir(parents=True)
        self.space = paths.resolve_workbench_space(self.p)
        self.source, self.outfit = "Assets/base.prefab", "Assets/outfit.prefab"
        for f in (self.source, self.outfit):
            (self.p/f).touch()
        self.job = studio.request(self.p, self.source, [dict(name="袖口",file=self.outfit)],sdk=False)
        self.calls = []
        self.stamps = {self.source:"base-v1",self.outfit:"outfit-v1"}
        for mock in (patch.object(studio.mochi,"binding",return_value={"pid":111}),
                     patch.object(studio,"_stamps",side_effect=self.stamp)):
            mock.start()
            self.addCleanup(mock.stop)

    def test_relocated_accessory_stops_sdk_when_visible_after_switch(self):
        def leaked(*args):
            data = self.step(*args)
            if args[3] == "verify":
                data.update(proxies=1, trackedProxies=1, leaked=["原装仍启用外套的 Halo"])
            return data
        with patch.object(studio,"_step",side_effect=leaked), patch.object(studio,"_build") as builder:
            with self.assertRaisesRegex(ValueError,"Halo"):
                studio.run(self.p,dict(self.job,sdk=True))
            builder.assert_not_called()
        self.assertEqual(studio.last(self.p)["failed_check"]["leaked"],["原装仍启用外套的 Halo"])
        self.assertEqual(wb._lease_info(self.space)["owner"],"none")

    def stamp(self,link,space,files):
        return [self.stamps[f] for f in files]

    def step(self,link,space,report,name,code,guard):
        self.calls.append(name)
        if name == "verify":
            return dict(issues=[],absent=[],bitCount=60,seq=[0,1,0],shots=[],names=[],
                        before=dict(skins=3,slots=4),after=dict(skins=2,slots=2,triangles=311,
                        textureBytes=450*1048576,physBones=9))
        dest = "Assets/"+name+".prefab"
        self.stamps[dest] = name
        return dict(dest=dest,stamp=name,accepted=[0] if name=="assemble" else 0,skipped=[],
                    key="test",missing=False,remaining=0,prior=0,rows=[],added=False,already=False,
                    copied=0,scaled=0)

    def test_path_and_duplicate(self):
        bad = self.root/"other.prefab"
        bad.touch()
        with self.assertRaises(ValueError):
            studio.prefab(self.p,bad)
        with self.assertRaises(ValueError):
            studio.request(self.p,self.source,[dict(name="bad",file=self.source)])

    def test_takeover_pauses_then_resumes_without_duplicate_or_hiding_budget(self):
        def step(*args):
            result = self.step(*args)
            if args[3]=="assemble":
                wb.set_lease(str(self.p),"takeover")
            return result
        with patch.object(studio,"_step",side_effect=step):
            with self.assertRaisesRegex(ValueError,"接管"):
                studio.run(self.p,self.job)
            paused = studio.last(self.p)
            self.assertEqual(paused["status"],"paused")
            self.assertTrue(wb._lease_info(self.space)["user_editing"])
            with self.assertRaisesRegex(ValueError,"接管"):
                studio.run(self.p,self.job,resume=True)
            wb.set_lease(str(self.p),"return_ai")
            state = studio.run(self.p,self.job,resume=True)
        self.assertEqual(state["id"],paused["id"])
        self.assertEqual(self.calls,["assemble","repair","optimize","verify"])
        self.assertEqual(state["status"],"review")
        self.assertIn("超预算",(Path(state["report"])/"summary.html").read_text("utf8"))

    def test_modified_prefab_or_candidate_never_replayed(self):
        with patch.object(studio,"_step",side_effect=self.step):
            state = studio.run(self.p,self.job)
            self.stamps[self.source]="base-v2"
            with self.assertRaisesRegex(ValueError,"源文件"):
                studio.run(self.p,self.job,resume=True)
            self.stamps[self.source]="base-v1"
            self.stamps[state["candidate"]]="manual"
            with self.assertRaisesRegex(ValueError,"手工"):
                studio.run(self.p,self.job,resume=True)
            self.assertEqual(len(self.calls),4)

    def test_trial_receipt_requires_valid_material_and_current_stamps(self):
        plan = dict(fid="a"*32,log=[],outfits=[dict(item="top",prefab="src")])
        steps = [dict(item=n,selected="top",mode="官方") for n in ("top","other")]
        entry = dict(id=plan["fid"],assembly=dict(fitting=dict(steps=steps)))
        info = dict(source=self.source,output=self.outfit,preview="try.prefab",sourceStamp="base-v1",
                    outputStamp="outfit-v1",badMaterials=1)
        for invalid in [info,dict(info,badMaterials=0,sourceStamp=None)]:
            bridge.record(self.space,plan,0,invalid)
            with self.assertRaisesRegex(ValueError,"试穿回执"):
                studio.from_receipt(self.p,entry,{})
        bridge.record(self.space,plan,0,dict(info,badMaterials=0))
        bridge.record(self.space,plan,0,dict(reviewExisting=info["preview"]))
        job = studio.from_receipt(self.p,entry,{})
        self.assertEqual(job["pending"],["top"])
        self.stamps[self.outfit]="outfit-v2"
        with self.assertRaisesRegex(ValueError,"试穿后变化"):
            studio.run(self.p,job)

    def test_invalid_check_blocks_sdk(self):
        def bad(*args):
            r = self.step(*args)
            if args[3]=="verify":
                r["issues"]=["broken_material"]
            return r
        with patch.object(studio,"_step",side_effect=bad),patch.object(studio,"_build") as build:
            with self.assertRaisesRegex(ValueError,"未通过"):
                studio.run(self.p,dict(self.job,sdk=True))
            build.assert_not_called()
        self.assertEqual(studio.last(self.p)["failed_check"]["issues"],["broken_material"])

    def test_timed_out_command_reads_its_own_receipt_once(self):
        def perform(link,space,code,surface):
            path = json.JSONDecoder().raw_decode(code.split("var outputFile=")[1])[0]
            Path(path).write_text('{"accepted":2}',encoding="utf8")
            raise TimeoutError()
        with patch.object(studio,"_execute",side_effect=perform) as call:
            self.assertEqual(studio._step({},self.space,self.root,"repair","",lambda:None),{"accepted":2})
            call.assert_called_once()

    def test_build_timeout_and_resume_use_one_sdk_request(self):
        bundle = self.root/"result.vrca"
        bundle.write_bytes(b"test-only")
        def launched(*args):
            (self.root/"sdk.start").touch()
            (self.root/"sdk.result").write_text("OK "+str(bundle),encoding="utf8")
            raise TimeoutError()
        with patch.object(studio,"_execute",side_effect=launched) as method:
            stored=studio._build({},self.space,self.root,"",lambda:None)
            self.assertEqual(stored["size"],9)
            self.assertNotEqual(Path(stored["path"]),bundle)
            bundle.unlink()
            self.assertEqual(studio._build({},self.space,self.root,"",lambda:None),stored)
            Path(stored["path"]).write_bytes(b"replaced")
            with self.assertRaisesRegex(ValueError,"更换"):
                studio._build({},self.space,self.root,"",lambda:None)
            method.assert_called_once()

    def test_pending_sdk_blocks_second_job(self):
        with patch.object(studio,"_step",side_effect=self.step):
            state = studio.run(self.p,self.job)
            (Path(state['report'])/"sdk.start").touch()
            with self.assertRaisesRegex(ValueError,"不能重复构建"):
                studio.run(self.p,self.job)
            self.assertEqual(len(self.calls),4)

    def test_managed_handoff_only_for_unchanged_completed_request(self):
        from qt_app.antigravity import ManagedRun
        fid = "b"*32
        file = self.space/"feedback"/(fid+".json")
        original = dict(id=fid,host="antigravity",message="test",assembly={"fitting":{"studio":{"sdk":True}}})
        for status,reason,blocked,edited in [
                ("addressed","end_turn",False,False),("waiting_user","end_turn",False,False),
                ("addressed","cancelled",False,False),("addressed","end_turn",True,False),
                ("addressed","end_turn",False,True)]:
            with self.subTest(status=status,reason=reason,blocked=blocked,edited=edited):
                paths.atomic_write_json(file,dict(original,status=status))
                actor = Mock(expected=4,fid=fid,space=self.space,original=original,project=self.p,
                             running=False,plan={"studio":True},pending={},converting=False,
                             studio_ready=False,lease_owner=None,tool_errors=0)
                actor._blocked.return_value=blocked
                ManagedRun._receive(actor,{"id":4,"result":{"stopReason":reason}})
                if edited:
                    paths.atomic_write_json(file,dict(original,status=status,message="new request"))
                ManagedRun._exited(actor)
                emit=actor.state.studio_requested.emit
                if status=="addressed" and reason=="end_turn" and not blocked and not edited:
                    emit.assert_called_once_with(str(self.p),original)
                else:
                    emit.assert_not_called()

    def test_accessories_do_not_replace_outfits(self):
        plan = dict(fid="c"*32,log=[],outfits=[dict(item="top",prefab="src"),dict(item="hair",prefab="h")])
        steps = [dict(item=n,selected=n,mode="官方") for n in ("base","top","hair")]
        entry = dict(id=plan["fid"],assembly=dict(target_id="base",fitting=dict(steps=steps)),
                     selected_resources=[dict(id="base",category="素体"),dict(id="top",category="衣服"),
                                         dict(id="hair",category="头发")])
        for i in range(2):
            bridge.record(self.space,plan,i,dict(source=self.source,output=self.outfit,preview="try.prefab",
                          sourceStamp="base-v1",outputStamp="outfit-v1",badMaterials=0))
        job = studio.from_receipt(self.p,entry,{})
        self.assertEqual(len(job["outfits"]),1)
        self.assertEqual(len(job["pending"]),1)
        self.assertIn("hair",job["pending"][0])
