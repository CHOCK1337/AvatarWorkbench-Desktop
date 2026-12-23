"""Local package discovery, safe boundaries, and the managed conversion hand-off."""
import io
import json
import sys
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services import mochi, mochi_bridge, antigravity_session as policy


def package(path, *files):
    with tarfile.open(path, "w:gz") as archive:
        for i, name in enumerate(files, 1):
            for part, data in [("asset", b"{}"), ("pathname", name.encode())]:
                info = tarfile.TarInfo(f"{i:032x}/{part}")
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return path


class FitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.fid = "7" * 32
        self.session = "antigravity-" + "b" * 32
        self.plan = {"fid": self.fid, "link": {"project": str(self.root), "instance": "abcdef01"},
                     "log": [], "target": "Another", "outfits": [dict(source="Moe", prefab="A")]}

    def test_target_and_ambiguous_folder(self):
        target = dict(id="a", bases=["Repi"])
        garment = dict(id="b", bases=["Eku", "Milfy"], category="衣服")
        native = dict(id="c", bases=["Repi", "Moe"], category="衣服")
        row = {"assembly": {"target_id": "a"}, "selected_resources": [target, native, garment]}
        self.assertEqual(mochi.routes(row), (target, [garment]))
        self.assertEqual(mochi.match_base("Assets/Milfy&Eku/Eku/Prefab/Kaihua_Eku.prefab", garment["bases"]), "Eku")
        self.assertEqual(mochi.match_base("Assets/Milfy&Eku/Milfy/Prefab/Blue.prefab", garment["bases"]), "Milfy")
        self.assertIsNone(mochi.match_base("Assets/Milfy&Eku/Blue.prefab", garment["bases"]))

    def test_embedded_profile_and_unknown_code(self):
        file = package(self.root/"a.unitypackage", mochi.EDITOR+"/config_template2another.json")
        z = self.root/"a.zip"
        with zipfile.ZipFile(z, "w") as f:
            f.write(file, "folder/Another_MochiFitter.unitypackage")
            f.write(file, "Another.unitypackage")
        result, = mochi.packages(z, self.root, True)
        self.assertEqual(len(mochi.manifest(result, "profile")), 1)
        for bad in ("Assets/../elsewhere.npz", mochi.EDITOR+"/plugin.dll", "Assets/foo.json"):
            with self.assertRaises(ValueError):
                mochi.manifest(package(file, bad), "profile")
        with self.assertRaises(ValueError):
            mochi.manifest(package(file, "Assets/coat.prefab", "Assets/Editor/Init.cs"), "garment")

    def test_profile_is_checked_not_guessed_from_name(self):
        path = self.root/"MochiFitterProfile_Moe.unitypackage"
        package(path, mochi.EDITOR+"/config_moe2template.json")
        self.assertFalse(mochi.pick_profiles([path], {"config_template2moe.json"}, []))
        self.assertTrue(mochi.pick_profiles([path], {"config_moe2template.json"}, []))
        two = package(self.root/"MochiFitterProfile_Moe2.unitypackage", mochi.EDITOR+"/config_moe2template.json",
                      mochi.EDITOR+"/another.npz")
        self.assertFalse(mochi.pick_profiles([path, two], {"config_moe2template.json"}, []))

    def test_missing_or_outside_refs_block_route(self):
        file = self.root/"config_a2template.json"
        data = dict.fromkeys(("poseDataPath", "fieldDataPath", "clothingAvatarDataPath", "baseAvatarDataPath"), "x.json")
        file.write_text(json.dumps(data))
        self.assertFalse(mochi.check_config(self.root, file.name))
        (self.root/"x.json").write_text('{"name":"Template"}')
        (self.root/"source.json").write_text('{"name":"A"}')
        data["clothingAvatarDataPath"] = "source.json"
        file.write_text(json.dumps(data))
        self.assertTrue(mochi.check_config(self.root, file.name))
        (self.root/"source.json").write_text('{"name":"Other"}')
        self.assertFalse(mochi.check_config(self.root, file.name))
        (self.root/"source.json").write_text('{"name":"A"}')
        data["fieldDataPath"] = "../x.json"
        file.write_text(json.dumps(data))
        self.assertFalse(mochi.check_config(self.root, file.name))

    def test_reentry_and_different_asset_at_same_path(self):
        p = self.root/"Assets/body.prefab"
        p.parent.mkdir()
        p.touch()
        guid = "3"*32
        p.with_suffix(".prefab.meta").write_text("guid: "+guid+"\n")
        with patch.object(mochi, "editor") as execute:
            for expected in [guid, "4"*32]:
                args = (self.plan["link"], None, {"Assets/body.prefab": expected}, lambda: None, [], "body")
                if expected == guid:
                    mochi.import_once(*args)
                else:
                    with self.assertRaises(ValueError):
                        mochi.import_once(*args)
            execute.assert_not_called()

    def test_new_permissions_are_scoped(self):
        def allowed(server, tool, **args):
            call = dict(name="call_mcp_tool", rawInput=dict(ServerName="awb_"+server+"_ab12cd34",
                                                          ToolName=tool, Arguments=args))
            return policy.routine_query(call, self.root, self.fid, self.plan)
        self.assertTrue(allowed("workbench","feedback_read",id=self.fid, include_addressed=True))
        self.assertFalse(allowed("workbench","feedback_read",id="a"*32,include_addressed=True))
        self.assertTrue(allowed("workbench","consumer_lease",session=self.session,action="busy"))
        self.assertFalse(allowed("workbench","consumer_lease",session=self.session,action="takeover"))
        self.assertTrue(allowed("unity","get_editor_state",instance="abcdef01"))
        self.assertFalse(allowed("unity","get_editor_state",instance="99999999"))
        self.assertFalse(allowed("unity","execute_editor_command",instance="abcdef01",code="pass"))
        self.assertFalse(allowed("unity","take_screenshot",instance="abcdef01",camera="scene",path="write.png"))
        self.assertTrue(allowed("mochi","convert_outfit",session=self.session,index=0))
        self.assertFalse(allowed("mochi","convert_outfit",session=self.session,index=1))
        self.assertFalse(allowed("mochi","try_on",session=self.session,index=0,code="command"))

    def test_busy_lease_and_takeover(self):
        lease = self.root/"consumer.json"
        lease.write_text(json.dumps(dict(session=self.session, active=True, busy=True,
                                         expires_at="2099-05-06T00:00:00+00:00")))
        args = {"session":self.session, "index":0}
        with patch.object(mochi_bridge,"convert",return_value={"running": True}) as run:
            mochi_bridge.call(self.plan,self.root,"convert_outfit",args)
            (self.root/"user-editing.json").touch()
            with self.assertRaises(ValueError):
                mochi_bridge.call(self.plan,self.root,"convert_outfit",args)
            run.assert_called_once()

    def test_stopped_owner_cannot_release_another_task(self):
        (self.root/"feedback").mkdir()
        receipt = self.root/"feedback"/(self.fid+".json")
        lease = self.root/"consumer.json"
        receipt.write_text(json.dumps(dict(id=self.fid,consumer_session=self.session)))
        other = "antigravity-"+"9"*32
        lease.write_text(json.dumps(dict(session=other, active=True, busy=True)))
        self.assertFalse(policy.release_ended(self.root,self.fid,self.session))
        self.assertFalse(policy.release_ended(self.root,self.fid,other))
        self.assertTrue(json.loads(lease.read_bytes())["busy"])
        lease.write_text(json.dumps(dict(session=self.session, active=True, busy=True)))
        self.assertTrue(policy.release_ended(self.root,self.fid,self.session))
        self.assertFalse(json.loads(lease.read_bytes())["active"])
        self.assertFalse(policy.release_ended(self.root,self.fid,self.session))

    def test_post_conversion_import_lag_only_rechecks_and_honors_takeover(self):
        (self.root/"consumer.json").write_text(json.dumps(dict(
            session=self.session,active=True,busy=True,expires_at="2099-05-06T00:00:00+00:00")))
        params = {"session":self.session, "index":0}
        lag = dict(running=False, status="Completed!", pendingImport=True, meshes=0, output=None)
        ready = dict(running=False, output="verified.prefab", meshes=5)
        with patch.object(mochi_bridge.time, "sleep"):
            with patch.object(mochi_bridge, "convert", side_effect=[lag, TimeoutError(), ready]) as run:
                self.assertEqual(mochi_bridge.call(self.plan,self.root,"convert_outfit",params), ready)
                self.assertEqual([c.args[2] for c in run.call_args_list], [True,False,False])
            with patch.object(mochi_bridge, "convert", return_value=lag) as run:
                pending = mochi_bridge.call(self.plan,self.root,"conversion_status",params)
                self.assertIsNone(pending["output"])
                self.assertNotEqual(pending["status"], "Completed!")
                self.assertEqual(run.call_count, 4)
            with patch.object(mochi_bridge, "convert", return_value=dict(lag, pendingImport=False)) as run:
                with self.assertRaises(ValueError):
                    mochi_bridge.call(self.plan,self.root,"try_on",params)
                run.assert_called_once_with(self.plan,0,False)
        with patch.object(mochi_bridge, "convert", return_value=lag) as run, patch.object(
                mochi_bridge.time, "sleep", side_effect=lambda _: (self.root/"user-editing.json").touch()):
            with self.assertRaises(ValueError):
                mochi_bridge.call(self.plan,self.root,"conversion_status",params)
            run.assert_called_once_with(self.plan,0,False)

    def test_poll_retries_only_read_and_does_not_repeat_write(self):
        (self.root/"consumer.json").write_text(json.dumps(dict(
            session=self.session,active=True,busy=True,expires_at="2099-05-06T00:00:00+00:00")))
        params = {"session":self.session, "index":0}
        with patch.object(mochi_bridge,"convert",side_effect=[TimeoutError(), {"running":False}]) as run, \
                patch.object(mochi_bridge.time,"sleep"):
            self.assertEqual(mochi_bridge.call(self.plan,self.root,"conversion_status",params),{"running":False})
            self.assertEqual([c.args[2] for c in run.call_args_list],[False,False])
        with patch.object(mochi_bridge,"convert",side_effect=TimeoutError()) as run:
            with self.assertRaises(TimeoutError):
                mochi_bridge.call(self.plan,self.root,"convert_outfit",params)
            run.assert_called_once_with(self.plan,0,True)
