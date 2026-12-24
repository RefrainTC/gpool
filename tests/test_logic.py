"""gpool core logic tests: python3 -m unittest discover -s tests"""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gpool  # noqa: E402

OC = dict(gpool.DEFAULT_OWNER)


def sample_conf():
    """The machines the tests use: a 2-GPU workstation, a lendable gaming desktop and two Slurm clusters."""
    nh = gpool.new_host
    return {"lang": "en", "owner_name": "Alice", "slurm_user": "alice", "auto_add_nodes": True, "notes": [], "hosts": {
        "ws": nh("ws", label="ws · 2× RTX 5080 16GB", aliases=["5080"], hostnames=["ws-host", "ws"], ssh="ws"),
        "desktop": nh("desktop", lend=True, label="desktop · RTX 5090 32GB", aliases=["5090"],
                      hostnames=["DESKTOP-1", "desktop-1", "desktop"], ssh="desktop"),
        "cluster1": nh("cluster1", "slurm", label="cluster1 · 4× RTX 4090", aliases=["c1"], hostnames=["cluster1"],
                       priority=3, gpus_total=4, gpu_mem_gb=24),
        "cluster2": nh("cluster2", "slurm", label="cluster2 · 4× RTX 4090", aliases=["c2"], hostnames=["cluster2"],
                       priority=4, gpus_total=4, gpu_mem_gb=24, max_gpus=2, yield_to=["bob"]),
    }}


def make_pool(d: Path, conf=None):
    (d / "conf").mkdir(parents=True, exist_ok=True)
    (d / "conf" / "pool.json").write_text(json.dumps(conf or sample_conf()), encoding="utf-8")
    return gpool.Pool(d / "conf", d / "state")


def win(idle=0, procs=(), fg="x", fs=False, steam=0):
    return {"ts": time.time(), "idle_s": idle, "fg": fg, "fs": fs, "steam_app": steam, "procs": list(procs)}


class OwnerStateTest(unittest.TestCase):
    def test_owner_mode_preempts(self):
        st = gpool.owner_state(dict(OC, mode="owner"), {}, win(9999), 1, 100)
        self.assertFalse(st["accept"])
        self.assertTrue(st["preempt"])

    def test_auto_default_lends_while_user_active(self):
        # default: lend even while you use the PC (video, coding); reclaim only for GPU use (games etc.)
        video = win(idle=0, fg="PotPlayerMini64", fs=True,
                    procs=[{"name": "PotPlayerMini64", "util": 45}, {"name": "chrome", "util": 8}])
        st = gpool.owner_state(dict(OC), {}, video, 1, 100)
        self.assertTrue(st["accept"])
        self.assertFalse(st["preempt"])

    def test_auto_idle_mode(self):
        oc = dict(OC, lend_when="idle")
        st = gpool.owner_state(oc, {}, win(idle=900), 1, 100)
        self.assertTrue(st["accept"])
        st = gpool.owner_state(oc, {}, win(idle=30), 1, 100)
        self.assertFalse(st["accept"])
        self.assertFalse(st["preempt"])  # just stops taking new work
        st = gpool.owner_state(dict(oc, preempt_when_active=True), {}, win(idle=30), 1, 100)
        self.assertTrue(st["preempt"])

    def test_auto_without_sampler_is_safe(self):
        st = gpool.owner_state(dict(OC), {}, None, None, 100)
        self.assertFalse(st["accept"])
        st = gpool.owner_state(dict(OC), {}, win(idle=9999), 999, 100)  # stale sample
        self.assertFalse(st["accept"])

    def test_lent_ignores_idle(self):
        st = gpool.owner_state(dict(OC, mode="lent"), {}, None, None, 100)
        self.assertTrue(st["accept"])

    def test_game_needs_confirmation_then_cooldown(self):
        rt = {}
        game = win(idle=0, procs=[{"pid": 1, "name": "Client-Win64-Shipping", "util": 95}])
        oc = dict(OC, mode="lent")
        st = gpool.owner_state(oc, rt, game, 1, 100)
        self.assertTrue(st["accept"])          # first sighting does not count
        st = gpool.owner_state(oc, rt, game, 1, 116)
        self.assertTrue(st["preempt"])         # sustained 15 s or more: reclaim
        self.assertEqual(st["game"]["name"], "Client-Win64-Shipping")
        st = gpool.owner_state(oc, rt, win(idle=0), 1, 130)
        self.assertFalse(st["accept"])         # cooling down
        self.assertFalse(st["preempt"])
        st = gpool.owner_state(oc, rt, win(idle=0), 1, 116 + 301)
        self.assertTrue(st["accept"])          # cooldown over

    def test_single_spike_does_not_preempt_or_cool(self):
        rt = {}
        oc = dict(OC, mode="lent")
        gpool.owner_state(oc, rt, win(procs=[{"name": "chrome", "util": 60}]), 1, 100)
        st = gpool.owner_state(oc, rt, win(), 1, 110)
        self.assertTrue(st["accept"])

    def test_fullscreen_game_is_immediate(self):
        rt = {}
        g = win(fg="eldenring", fs=True, procs=[{"name": "eldenring", "util": 12}])
        st = gpool.owner_state(dict(OC), rt, g, 1, 100)
        self.assertTrue(st["preempt"])           # strong signal: no 15 s wait
        self.assertEqual(st["game"]["why"], "fullscreen")

    def test_browser_fullscreen_is_not_game(self):
        g = win(fg="chrome", fs=True, procs=[{"name": "chrome", "util": 20}])
        self.assertIsNone(gpool.detect_game(g, OC))
        g = win(fg="chrome", fs=True, procs=[{"name": "chrome", "util": 70}])   # heavy 3D in a browser still counts
        self.assertEqual(gpool.detect_game(g, OC)[2], "util")

    def test_steam_signal(self):
        g = win(steam=1245620, procs=[{"name": "somegame", "util": 11}])
        self.assertEqual(gpool.detect_game(g, OC)[2], "steam")
        self.assertIsNone(gpool.detect_game(win(steam=0, procs=[{"name": "somegame", "util": 11}]), OC))

    def test_ignore_and_name_lists(self):
        g = win(procs=[{"name": "vlc", "util": 80}])
        self.assertIsNone(gpool.detect_game(g, OC))
        self.assertEqual(gpool.detect_game(g, dict(OC, game_names=["vlc"]))[2], "name")  # the game list beats the ignore list
        self.assertIsNone(gpool.detect_game(win(procs=[{"name": "Blender", "util": 80}]),
                                            dict(OC, ignore_names=["blender"])))

    def test_seen_apps(self):
        rt = {}
        w = win(procs=[{"name": "LM Studio", "util": 40}, {"name": "dwm", "util": 50}, {"name": "Code", "util": 1}])
        gpool.owner_state(dict(OC), rt, w, 1, 100)
        self.assertEqual(list(rt["seen"]), ["lm studio"])
        self.assertEqual(rt["seen"]["lm studio"]["max_util"], 40)

    def test_ignored_processes(self):
        procs = [{"name": "vmwp", "util": 99}, {"name": "dwm", "util": 40}, {"name": "chrome", "util": 3}]
        self.assertIsNone(gpool.detect_game(win(procs=procs), OC))
        self.assertEqual(gpool.detect_game(win(procs=[{"name": "MyGame", "util": 2}]),
                                           dict(OC, game_names=["mygame.exe"]))[0], "MyGame")


def native_report(host, gpus):
    return {"host": host, "hostname": host, "gpus": gpus}


def gpu(i, used=0, total=16303, procs=None, name="RTX 5080"):
    return {"index": i, "uuid": f"u{i}", "name": name, "mem_total": total, "mem_used": used,
            "util": 0, "temp": 40, "procs": procs or [], "procs_known": True}


class PoolBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.pool = make_pool(d)
        p = self.pool
        p.boot = 0   # pretend the server has been up for a long time (idle checks count from server start)
        p.node_report_in(native_report("ws", [gpu(0), gpu(1)]))
        p.node_report_in({"host": "desktop", "hostname": "DESKTOP-1",
                          "gpus": [gpu(0, used=4400, total=32607, name="RTX 5090")],
                          "wsl": {"procs": []}, "windows": win(idle=0)})
        jobs = [{"id": "1", "user": "bob", "state": "RUNNING", "gpus": 2},
                {"id": "2", "user": "alice", "state": "RUNNING", "gpus": 1}]
        p.slurm["cluster1"] = {"ts": time.time(), "ok": True, "jobs": [], "gpus": [], "node_state": "idle"}
        p.slurm["cluster2"] = {"ts": time.time(), "ok": True, "jobs": jobs, "gpus": [], "node_state": "mixed"}

    def tearDown(self):
        self.tmp.cleanup()

    def req(self, **kw):
        r = {"gpus": 1, "mem_gb": 0, "hosts": [], "kinds": ["local"], "holder": "t", "project": "p",
             "purpose": "", "allow_preemptible": True}
        r.update(kw)
        return r


class PoolTest(PoolBase):
    def test_local_prefers_priority_then_5090(self):
        r = self.pool.claim(self.req())
        self.assertTrue(r["ok"])
        self.assertEqual(r["lease"]["host"], "ws")
        r2 = self.pool.claim(self.req())
        self.assertEqual(r2["lease"]["host"], "ws")
        self.assertNotEqual(r["lease"]["gpus"], r2["lease"]["gpus"])
        r3 = self.pool.claim(self.req())
        self.assertEqual(r3["lease"]["host"], "desktop")   # auto mode: lend while the owner isn't gaming
        # 3 GB kept for Windows: 32607-4400-3072 MB
        self.assertAlmostEqual(r3["lease"]["mem_budget_gb"], (32607 - 4400 - 3072) / 1024, delta=0.1)
        self.assertIn("GPOOL_GPU_MEM_GB", r3["lease"]["env"])

    def test_5090_refused_while_gaming(self):
        p = self.pool
        p.node_report_in({"host": "desktop", "gpus": [gpu(0, used=9000, total=32607)], "wsl": {"procs": []},
                          "windows": win(fg="game", fs=True, procs=[{"name": "game", "util": 90}])})
        r = p.claim(self.req(hosts=["desktop"]))
        self.assertFalse(r["ok"])
        self.assertIn("game", r["why"]["desktop"])

    def test_5090_when_lent_and_mem_fit(self):
        self.pool.set_mode("5090", {"mode": "lent"})
        r = self.pool.claim(self.req(mem_gb=24))
        self.assertTrue(r["ok"])
        self.assertEqual(r["lease"]["host"], "desktop")
        r = self.pool.claim(self.req(mem_gb=30))  # Windows uses 4.4 GB of the 32 GB card
        self.assertFalse(r["ok"])

    def test_no_preempt_flag(self):
        self.pool.set_mode("5090", {"mode": "lent"})
        r = self.pool.claim(self.req(mem_gb=20, allow_preemptible=False))
        self.assertFalse(r["ok"])

    def test_unmanaged_process_blocks_gpu(self):
        self.pool.node_report_in(native_report("ws", [
            gpu(0, used=13000, procs=[{"pid": 5, "mem_mb": 13000, "lease": None, "cmd": "vllm"}]), gpu(1)]))
        r = self.pool.claim(self.req(gpus=2, hosts=["ws"]))
        self.assertFalse(r["ok"])
        r = self.pool.claim(self.req(gpus=1, hosts=["ws"]))
        self.assertEqual(r["lease"]["gpus"], [1])

    def test_owner_preempts_running_lease(self):
        p = self.pool
        p.set_mode("5090", {"mode": "lent"})
        r = p.claim(self.req(hosts=["desktop"], heartbeat=True))
        lid = r["lease"]["id"]
        hb = p.heartbeat(lid, {"pid": 10, "pgid": 10, "hostname": "DESKTOP-1"})
        self.assertEqual(hb["action"], "none")
        p.set_mode("5090", {"mode": "owner"})
        hb = p.heartbeat(lid, {})
        self.assertEqual(hb["action"], "preempt")
        resp = p.node_report_in({"host": "desktop", "gpus": [gpu(0, total=32607)], "wsl": {"procs": []},
                                 "windows": win()})
        self.assertEqual(resp["kill"][0]["lease"], lid)
        self.assertEqual(resp["kill_unmanaged"]["mode"], "agents")  # by default only unregistered agent processes are stopped
        p.release(lid, {"reason": "preempted"})
        self.assertEqual(p.leases[lid]["status"], "ended")

    def test_until_switches_mode(self):
        p = self.pool
        p.set_mode("5090", {"mode": "lent", "until": time.time() - 1, "then": "owner"})
        p.housekeep()
        self.assertEqual(p.hosts["desktop"]["owner"]["mode"], "owner")

    def test_fifo_queue(self):
        p = self.pool
        a = p.claim(self.req(gpus=2, hosts=["ws"]))
        self.assertTrue(a["ok"])
        w1 = p.claim(self.req(gpus=1, hosts=["ws"], wait=True, holder="first"))
        self.assertTrue(w1["queued"])
        w2 = p.claim(self.req(gpus=1, hosts=["ws"], wait=True, holder="second"))
        self.assertEqual(w2["position"], 2)
        p.release(a["lease"]["id"], {})
        # the second polls first and must not jump the queue... but both GPUs are free, so both get one
        r2 = p.claim(dict(self.req(gpus=1, hosts=["ws"], wait=True), waiter_id=w2["waiter_id"]))
        self.assertTrue(r2["ok"])
        r1 = p.claim(dict(self.req(gpus=1, hosts=["ws"], wait=True), waiter_id=w1["waiter_id"]))
        self.assertTrue(r1["ok"])

    def test_fifo_blocks_jumping(self):
        p = self.pool
        a = p.claim(self.req(gpus=2, hosts=["ws"]))
        w1 = p.claim(self.req(gpus=2, hosts=["ws"], wait=True, holder="big"))
        p.release(a["lease"]["id"], {})
        # a new 1-GPU request must not take GPUs a queued 2-GPU request is waiting for
        r = p.claim(self.req(gpus=1, hosts=["ws"]))
        self.assertFalse(r["ok"])
        r1 = p.claim(dict(self.req(gpus=2, hosts=["ws"], wait=True), waiter_id=w1["waiter_id"]))
        self.assertTrue(r1["ok"])

    def test_slurm_policy(self):
        p = self.pool
        # cluster2: Bob runs but has nothing pending; cap 2 GPUs, alice already holds 1
        r = p.claim(self.req(gpus=1, kinds=["slurm"], hosts=["cluster2"]))
        self.assertTrue(r["ok"])
        r = p.claim(self.req(gpus=1, kinds=["slurm"], hosts=["cluster2"]))
        self.assertFalse(r["ok"])
        self.assertIn("cap", r["why"]["cluster2"])
        # Bob has a pending job → yield
        p.slurm["cluster2"]["jobs"].append({"id": "3", "user": "bob", "state": "PENDING", "gpus": 1})
        r = p.claim(self.req(gpus=1, kinds=["slurm"], hosts=["cluster2"]))
        self.assertIn("yielding", r["why"]["cluster2"])
        # automatic choice: cluster1 is empty
        r = p.claim(self.req(gpus=4, kinds=["slurm"]))
        self.assertEqual(r["lease"]["host"], "cluster1")
        self.assertTrue(r["lease"]["status"] == "submitting")

    def test_slurm_lease_lifecycle(self):
        p = self.pool
        r = p.claim(self.req(gpus=1, kinds=["slurm"], hosts=["cluster1"]))
        lid = r["lease"]["id"]
        p.set_slurm_job(lid, {"jobid": "77"})
        p.slurm["cluster1"] = {"ts": time.time() + 10, "ok": True, "node_state": "mixed",
                           "jobs": [{"id": "77", "user": "alice", "state": "RUNNING", "gpus": 1}], "gpus": []}
        p.housekeep()
        self.assertEqual(p.leases[lid]["status"], "running")
        p.slurm["cluster1"] = {"ts": time.time() + 20, "ok": True, "node_state": "idle", "jobs": [], "gpus": []}
        p.housekeep()
        self.assertEqual(p.leases[lid]["status"], "ended")

    def test_shared_account_cluster(self):
        """A cluster where the whole group submits as one user: only gpool's own jobs are yours."""
        p = self.pool
        self.assertTrue(p.set_policy("cluster2", {"slurm_user": "lab", "shared_account": "true", "yield_to": "",
                                                  "sbatch_args": "--qos=labqos"})["ok"])
        p.slurm["cluster2"]["jobs"] = [{"id": "1", "user": "lab", "state": "RUNNING", "gpus": 2},   # a labmate
                                       {"id": "2", "user": "bob", "state": "RUNNING", "gpus": 1}]
        sv = p.slurm_view("cluster2")
        self.assertEqual(sv["my_gpus"], 0)                       # the labmate's 2 GPUs are not yours
        self.assertEqual(sv["users"]["lab"]["running"], 2)
        r = p.claim(self.req(gpus=1, kinds=["slurm"], hosts=["cluster2"]))   # cap 2 is still free
        self.assertTrue(r["ok"])
        p.set_slurm_job(r["lease"]["id"], {"jobid": "9"})
        p.slurm["cluster2"]["jobs"].append({"id": "9", "user": "lab", "state": "RUNNING", "gpus": 1})
        p.slurm["cluster2"]["gpus"] = [{"index": 0, "job": "9", "user": "lab"}, {"index": 1, "job": "1", "user": "lab"}]
        sv = p.slurm_view("cluster2")
        self.assertEqual(sv["my_gpus"], 1)
        self.assertEqual((sv["users"]["alice"]["running"], sv["users"]["lab"]["running"]), (1, 2))
        self.assertEqual([g["user"] for g in sv["gpus"]], ["alice", "lab"])   # the dashboard sees yours as yours
        p.record_history(time.time())
        h = p.history_view(1)
        lab = {g["key"]: h["labels"][g["points"][-1][3]] for g in h["gpus"]}
        self.assertTrue(lab["cluster2/0"].startswith("S|p|alice|"))
        self.assertTrue(lab["cluster2/1"].startswith("S|lab|lab|"))
        guide = gpool.render_guide(p)
        self.assertIn("shared account lab", guide)
        self.assertIn("--qos=labqos", guide)
        # not shared: every job of the cluster user counts, under the cluster's own user name
        p.set_policy("cluster2", {"shared_account": "false"})
        self.assertEqual(p.slurm_view("cluster2")["my_gpus"], 3)
        # shared, and the cluster user is also the pool's user: a labmate's job is marked, not taken for yours
        p.release(r["lease"]["id"], {})
        p.set_policy("cluster2", {"slurm_user": "", "shared_account": "true"})
        p.slurm["cluster2"]["jobs"] = [{"id": "5", "user": "alice", "state": "PENDING", "gpus": 1}]
        sv = p.slurm_view("cluster2")
        self.assertEqual((sv["my_gpus"], list(sv["users"])), (0, ["alice (shared)"]))

    def test_slurm_poll_parallel(self):
        """A cluster that hangs (VPN down) must not hold up the others."""
        p = self.pool
        def fake(h, timeout=25):
            if h["ssh"] == "cluster1":
                time.sleep(1.0)
                raise RuntimeError("ssh: connect timed out")
            return {"gpus": [], "jobs": [], "node_state": "idle", "sys_raw": {}, "tz": 4}
        old = gpool.poll_slurm_host
        gpool.poll_slurm_host = fake
        try:
            t0 = time.time()
            gpool.slurm_poll_once(p)
            dt = time.time() - t0
        finally:
            gpool.poll_slurm_host = old
        self.assertLess(dt, 1.8)
        self.assertFalse(p.slurm["cluster1"]["ok"])
        self.assertTrue(p.slurm["cluster2"]["ok"])

    def test_policy_update_and_persist(self):
        p = self.pool
        r = p.set_policy("cluster2", {"max_gpus": "", "yield_to": "bob, carol", "notes": "free for all at night"})
        self.assertTrue(r["ok"])
        self.assertIsNone(p.hosts["cluster2"]["max_gpus"])
        self.assertEqual(p.hosts["cluster2"]["yield_to"], ["bob", "carol"])
        saved = json.loads(p.conf_path.read_text(encoding="utf-8"))
        self.assertIn(("host", "cluster2", "free for all at night"), [(n["scope"], n["target"], n["text"]) for n in saved["notes"]])
        r = p.set_policy("5090", {"owner.idle_minutes": "20"})
        self.assertEqual(p.hosts["desktop"]["owner"]["idle_minutes"], 20.0)

    def test_heartbeat_expiry_and_revive(self):
        p = self.pool
        r = p.claim(self.req(hosts=["ws"], heartbeat=True))
        lid = r["lease"]["id"]
        p.leases[lid]["expires"] = time.time() - 1
        p.housekeep()
        self.assertEqual(p.leases[lid]["status"], "ended")
        hb = p.heartbeat(lid, {})
        self.assertEqual(p.leases[lid]["status"], "active")
        self.assertEqual(hb["action"], "none")

    def test_estimate_wait(self):
        p = self.pool
        a = p.claim(self.req(gpus=2, hosts=["ws"], est_hours=1))
        self.assertTrue(a["ok"])
        r = p.claim(self.req(gpus=1, hosts=["ws"], wait=True))
        self.assertTrue(r["queued"])
        self.assertAlmostEqual(r["eta_s"], 3600, delta=5)
        p.update_lease(a["lease"]["id"], {"eta_hours": 0.5, "progress": "step 5/10"})
        self.assertAlmostEqual(p.estimate_wait(self.req(gpus=1, hosts=["ws"])), 1800, delta=5)

    def test_idle_warn_and_offline_cleanup(self):
        p = self.pool
        r = p.claim(self.req(hosts=["ws"]))
        lid = r["lease"]["id"]
        p.leases[lid]["created"] -= 3600
        self.assertTrue(p.lease_public(p.leases[lid])["idle_warn"])
        p.nodes["ws"]["ts"] -= gpool.NODE_STALE + 1
        p.housekeep()
        p.offline_since["ws"] -= gpool.OFFLINE_END + 1
        p.housekeep()
        self.assertEqual(p.leases[lid]["status"], "ended")
        self.assertTrue(any(a["key"] == "offline:ws" for a in p.alerts.values()))
        p.node_report_in(native_report("ws", [gpu(0), gpu(1)]))
        self.assertFalse(any(a["key"] == "offline:ws" for a in p.alerts.values()))

    def test_manual_alert(self):
        p = self.pool
        r = p.add_alert({"msg": "cluster2 GPU2 fell off the bus", "host": "cluster2", "by": "agent-x"})
        self.assertTrue(r["ok"])
        self.assertEqual(len(p.snapshot()["alerts"]), 1)
        p.resolve_alert(r["alert"]["id"], {})
        self.assertEqual(len(p.snapshot()["alerts"]), 0)

    def test_snapshot_serializable(self):
        json.dumps(self.pool.snapshot(), ensure_ascii=False)

    def test_agent_snapshot_redacts_windows(self):
        p = self.pool
        p.node_report_in({"host": "desktop", "gpus": [gpu(0, total=32607)], "wsl": {"procs": []},
                          "windows": win(fg="secretapp", procs=[{"name": "secretapp", "util": 50}])})
        snap = json.dumps(p.snapshot("agent"), ensure_ascii=False)
        self.assertNotIn("secretapp", snap)
        self.assertIn("secretapp", json.dumps(p.snapshot("owner"), ensure_ascii=False))

    def test_kill_unmanaged_migration_and_choice(self):
        p = self.pool
        p.conf["hosts"]["desktop"]["owner"]["kill_unmanaged"] = True
        p.save_conf()
        p2 = gpool.Pool(p.conf_dir, p.state_dir)
        self.assertEqual(p2.hosts["desktop"]["owner"]["kill_unmanaged"], "all")
        self.assertFalse(p.set_policy("5090", {"owner.kill_unmanaged": "maybe"})["ok"])
        self.assertTrue(p.set_policy("5090", {"owner.kill_unmanaged": "none"})["ok"])

    def test_waiter_survives_server_restart(self):
        p = self.pool
        p.claim(self.req(gpus=2, hosts=["ws"]))
        w = p.claim(self.req(gpus=1, hosts=["ws"], wait=True, holder="old"))
        p.waiters.clear()                                   # simulate a server restart
        newer = p.claim(self.req(gpus=1, hosts=["ws"], wait=True, holder="new"))
        again = p.claim(dict(self.req(gpus=1, hosts=["ws"], wait=True, holder="old"),
                             waiter_id=w["waiter_id"], queued_at=w["queued_at"]))
        self.assertEqual(again["position"], 1)
        self.assertEqual(p.claim(dict(self.req(gpus=1, hosts=["ws"], wait=True),
                                      waiter_id=newer["waiter_id"]))["position"], 2)

    def test_history_and_project_slots(self):
        p = self.pool
        a = p.claim(self.req(hosts=["ws"], project="alpha"))
        b = p.claim(self.req(hosts=["ws"], project="beta"))
        p.slurm["cluster2"]["gpus"] = [{"index": 0, "util": 90, "mem_used": 20000, "mem_total": 24564, "job": "1"}]
        t = time.time()
        p.record_history(t)
        p.release(a["lease"]["id"], {})
        p.record_history(t + 60)
        h = p.history_view(1)
        keys = [g["key"] for g in h["gpus"]]
        self.assertIn("ws/0", keys)
        self.assertIn("cluster2/0", keys)
        g0 = next(g for g in h["gpus"] if g["key"] == f"ws/{a['lease']['gpus'][0]}")
        labs = [h["labels"][pt[3]] for pt in g0["points"]]
        self.assertTrue(any(x.startswith("L|alpha|") for x in labs))
        self.assertEqual(labs[-1], "")
        lc = next(g for g in h["gpus"] if g["key"] == "cluster2/0")
        self.assertTrue(h["labels"][lc["points"][0][3]].startswith("S|bob|"))
        self.assertEqual(p.projects["alpha"]["slot"], 0)
        self.assertEqual(p.projects["beta"]["slot"], 1)       # color slots are fixed, not by rank
        p.save_history()
        p2 = gpool.Pool(p.conf_dir, p.state_dir)
        self.assertEqual(len(p2.history["ws/0"]), len(p.history["ws/0"]))


class NotesMessagesTest(PoolBase):
    """Notes (lazy) + messages (instant) + queue moves + idle broadcast + detail views."""

    def test_old_notes_migrate(self):
        d = Path(self.tmp.name) / "old"
        (d / "conf").mkdir(parents=True)
        conf = sample_conf()
        conf.pop("notes")
        conf["pool_notes"] = "don't touch /data"
        conf["hosts"]["cluster2"]["notes"] = "Bob first"
        conf["hosts"]["desktop"].pop("idle_notify_minutes")
        (d / "conf" / "pool.json").write_text(json.dumps(conf), encoding="utf-8")
        p = gpool.Pool(d / "conf", d / "state")
        got = {(n["scope"], n["target"], n["text"]) for n in p.conf["notes"]}
        self.assertEqual(got, {("global", "", "don't touch /data"), ("host", "cluster2", "Bob first")})
        self.assertEqual(p.conf["pool_notes"], "")
        self.assertEqual(p.conf["hosts"]["desktop"]["idle_notify_minutes"], 30)   # old configs get the idle reminder
        p.set_policy("desktop", {"idle_notify_minutes": ""})                       # once the owner turns it off it stays off
        self.assertIsNone(gpool.Pool(d / "conf", d / "state").conf["hosts"]["desktop"]["idle_notify_minutes"])

    def test_note_scopes_reach_the_right_claims(self):
        p = self.pool
        p.add_note({"scope": "global", "text": "G"})
        p.add_note({"scope": "host", "target": "5080", "text": "H"})
        p.add_note({"scope": "gpu", "target": "ws/1", "text": "GPU1"})
        p.add_note({"scope": "project", "target": "alpha", "text": "P"})
        p.add_note({"scope": "host", "target": "cluster1", "text": "other"})
        p.add_note({"scope": "global", "text": "old", "expires": time.time() - 1})
        self.assertFalse(p.add_note({"scope": "gpu", "target": "nope/1", "text": "x"})["ok"])
        r = p.claim(self.req(hosts=["ws"], gpus=2, project="alpha"))
        texts = [n["text"] for n in r["notes"]]
        self.assertEqual(texts, ["G", "H", "GPU1", "P"])     # global → host → GPU → project; nothing elsewhere / expired
        lid = r["lease"]["id"]
        p.add_note({"scope": "lease", "target": lid, "text": "keep it under 2 hours"})
        self.assertIn("keep it under 2 hours", [n["text"] for n in p.lease_notes(p.leases[lid])])
        p.release(lid, {})
        self.assertNotIn("keep it under 2 hours", [n["text"] for n in p.snapshot()["notes"]])
        p.housekeep(time.time())
        self.assertNotIn("old", [n["text"] for n in p.conf["notes"]])

    def test_message_delivery_inbox_heartbeat_reply(self):
        p = self.pool
        r = p.claim(self.req(hosts=["ws"], holder="a1", session="S1", heartbeat=True))
        lid = r["lease"]["id"]
        p.claim(self.req(hosts=["ws"], holder="a2", session="S2"))
        out = p.add_note({"scope": "gpu", "target": f"ws/{r['lease']['gpus'][0]}", "text": "lower the batch size",
                          "notify": True, "save": False})
        self.assertNotIn("note", out)
        m = out["message"]
        self.assertEqual([x["holder"] for x in m["recipients"]], ["a1"])   # only to whoever uses this GPU
        self.assertEqual(p.inbox("a2", "S2")["messages"], [])
        got = p.inbox("a1", "S1", via="hook")["messages"]
        self.assertEqual([x["text"] for x in got], ["lower the batch size"])
        self.assertEqual(p.inbox("a1", "S1")["messages"], [])            # delivered once
        hb = p.heartbeat(lid, {})
        self.assertEqual([x["text"] for x in hb["messages"]], ["lower the batch size"])   # also printed once in the task log
        self.assertEqual(p.heartbeat(lid, {})["messages"], [])
        self.assertTrue(p.reply_message(m["id"], {"holder": "a1", "text": "ok"})["ok"])
        snap = p.snapshot()
        mm = next(x for x in snap["messages"] if x["id"] == m["id"])
        self.assertEqual(mm["n_delivered"], 1)
        self.assertEqual(mm["replies"][0]["text"], "ok")

    def test_same_agent_counted_once(self):
        p = self.pool
        a = p.claim(self.req(hosts=["ws"], holder="a1", heartbeat=True))["lease"]["id"]         # no session
        b = p.claim(self.req(hosts=["ws"], holder="a1", session="S1", heartbeat=True))["lease"]["id"]
        m = p.send_message("host", "ws", "save a checkpoint")
        self.assertEqual([(r["key"], sorted(p_leases)) for r in m["recipients"] for p_leases in [gpool.msg_leases(r)]],
                         [("s:S1", sorted([a, b]))])
        self.assertEqual(len(p.inbox("a1", "S1")["messages"]), 1)
        self.assertEqual([x["text"] for x in p.heartbeat(a, {})["messages"]], ["save a checkpoint"])   # printed in both task logs
        self.assertEqual([x["text"] for x in p.heartbeat(b, {})["messages"]], ["save a checkpoint"])

    def test_global_broadcast_reaches_idle_agents(self):
        p = self.pool
        p.touch_agent({"holder": "writer", "session": "W1", "project": "paper"})
        p.touch_agent({"holder": "stale", "session": "X"})
        p.agents["s:X"]["last"] = time.time() - 10 * 3600
        m = p.send_message("global", "", "cluster2 maintenance tonight")
        self.assertEqual([x["holder"] for x in m["recipients"]], ["writer"])
        self.assertEqual(len(p.inbox("writer", "W1")["messages"]), 1)
        self.assertTrue(p.add_note({"scope": "agent", "target": "s:W1", "text": "just for you"})["ok"])
        self.assertEqual(p.inbox("writer", "W1")["messages"][0]["text"], "just for you")

    def test_queue_reorder_and_remove(self):
        p = self.pool
        p.claim(self.req(gpus=2, hosts=["ws"]))
        ws = [p.claim(self.req(hosts=["ws"], wait=True, holder=f"w{i}"))["waiter_id"] for i in range(3)]
        self.assertTrue(p.move_waiter(ws[2], {"action": "top"})["ok"])
        self.assertEqual([w["req"]["holder"] for w in p.waiters], ["w2", "w0", "w1"])
        p.move_waiter(ws[0], {"action": "down"})
        self.assertEqual([w["req"]["holder"] for w in p.waiters], ["w2", "w1", "w0"])
        self.assertEqual(p.claim(dict(self.req(hosts=["ws"], wait=True, holder="w1"), waiter_id=ws[1]))["position"], 2)
        p.move_waiter(ws[1], {"action": "remove", "reason": "not urgent"})
        r = p.claim(dict(self.req(hosts=["ws"], wait=True, holder="w1"), waiter_id=ws[1], queued_at=1.0))
        self.assertTrue(r.get("removed"))                                  # not put back by restart recovery
        self.assertIn("not urgent", p.inbox("w1")["messages"][0]["text"])
        p2 = gpool.Pool(p.conf_dir, p.state_dir)                             # the queue survives restarts
        self.assertEqual([w["req"]["holder"] for w in p2.waiters], ["w2", "w0"])

    def test_demand_notified_when_gpu_frees(self):
        p = self.pool
        a = p.claim(self.req(gpus=2, hosts=["ws"]))
        r = p.claim(self.req(hosts=["ws"], holder="needy", session="N"))
        self.assertFalse(r["ok"])
        p.check_demands(time.time())
        self.assertEqual(p.inbox("needy", "N")["messages"], [])
        p.release(a["lease"]["id"], {})
        p.check_demands(time.time())
        got = p.inbox("needy", "N")["messages"]
        self.assertEqual(len(got), 1)
        self.assertIn("ws", got[0]["text"])

    def test_idle_advertise(self):
        p = self.pool
        p.hosts["desktop"]["owner"]["mode"] = "lent"
        p.hosts["ws"]["idle_notify_minutes"] = None
        p.touch_agent({"holder": "ag", "session": "A"})
        t = time.time()
        p.check_idle(t)
        p.check_idle(t + 20 * 60)
        self.assertEqual(p.inbox("ag", "A")["messages"], [])
        p.check_idle(t + 31 * 60)
        got = p.inbox("ag", "A")["messages"]
        self.assertEqual(len(got), 1)
        self.assertIn("desktop", got[0]["text"])
        p.check_idle(t + 60 * 60)
        self.assertEqual(p.inbox("ag", "A")["messages"], [])               # no repeats

    def test_owner_stop_no_requeue(self):
        p = self.pool
        r = p.claim(self.req(hosts=["ws"], heartbeat=True))
        lid = r["lease"]["id"]
        p.heartbeat(lid, {"pid": 123, "pgid": 123, "hostname": "x"})
        self.assertTrue(p.stop_lease(lid, {"reason": "make room"})["ok"])
        hb = p.heartbeat(lid, {})
        self.assertEqual(hb["action"], "preempt")
        self.assertTrue(hb["no_requeue"])

    def test_details_and_stats(self):
        p = self.pool
        g = gpu(0)
        g.update(temp=55, power=120.0)
        p.node_report_in(dict(native_report("ws", [g, gpu(1)]), sys={"cpu": 12, "mem_total": 64000,
                                                                          "mem_used": 9000, "load": [1, 1, 1]}))
        r = p.claim(self.req(hosts=["ws"], heartbeat=True))
        lid = r["lease"]["id"]
        p.update_lease(lid, {"progress": "ep 1", "eta_hours": 1, "metrics": {"loss": 0.5}, "step": 10})
        p.update_lease(lid, {"progress": "ep 2", "metrics": {"loss": "0.4", "bad": "x"}, "step": 20})
        d = p.gpu_detail("ws", 0)
        self.assertTrue(d["ok"])
        self.assertEqual(d["gpu"]["temp"], 55)
        self.assertTrue(d["series"]["temp"] and d["series"]["util"])
        self.assertTrue(p.host_detail("5080")["ok"])
        ld = p.lease_detail(lid)
        self.assertEqual([x[1] for x in ld["lease"]["metrics"]["loss"]], [0.5, 0.4])
        self.assertNotIn("bad", ld["lease"]["metrics"])
        self.assertEqual([x[1] for x in ld["lease"]["progress_log"]], ["ep 1", "ep 2"])
        self.assertEqual(p.lease_public(p.leases[lid])["metric_names"], ["loss"])
        p.record_history(time.time())
        st = p.stats()
        self.assertIn("ws", st["hosts"])
        json.dumps(st)
        json.dumps(p.host_detail("cluster2", "6"))


class FeatureTest(PoolBase):
    """Features borrowed from mature schedulers: GPU-type matching, per-project caps, idempotency keys, idle nudges."""

    def test_gpu_type_filter(self):
        p = self.pool
        p.set_mode("5090", {"mode": "lent"})
        r = p.claim(self.req(gpu_type=["5090"]))
        self.assertEqual(r["lease"]["host"], "desktop")
        r = p.claim(self.req(gpu_type=["a100"], kinds=["local", "slurm"]))
        self.assertFalse(r["ok"])
        self.assertIn("a100", r["why"]["ws"])
        p.hosts["cluster1"]["gpu_name"] = "RTX 4090"
        cands, why = p.candidates(self.req(gpu_type=["4090"], kinds=["slurm"]), {})
        self.assertEqual({c["host"] for c in cands}, {"cluster1", "cluster2"})

    def test_project_cap(self):
        p = self.pool
        self.assertTrue(p.set_pool({"max_gpus_per_project": 2})["ok"])
        self.assertTrue(p.claim(self.req())["ok"])
        r = p.claim(self.req(gpus=2))
        self.assertFalse(r["ok"])
        self.assertIn("at most 2", r["why"]["ws"])
        self.assertTrue(p.claim(self.req())["ok"])
        self.assertFalse(p.claim(self.req())["ok"])
        self.assertTrue(p.claim(self.req(project="other"))["ok"])   # other projects are not affected
        self.assertFalse(p.claim(self.req(kinds=["slurm"]))["ok"])   # Slurm GPUs count too
        p.set_pool({"max_gpus_per_project": None})
        self.assertTrue(p.claim(self.req(kinds=["slurm"]))["ok"])

    def test_idempotency_key(self):
        p = self.pool
        a = p.claim(self.req(key="eval-3000"))
        b = p.claim(self.req(key="eval-3000"))
        self.assertTrue(b["duplicate"])
        self.assertEqual(a["lease"]["id"], b["lease"]["id"])
        self.assertEqual(len(p.active_leases()), 1)
        self.assertFalse(p.claim(self.req(key="eval-3000", project="other")).get("duplicate"))
        p.release(a["lease"]["id"], {})
        c = p.claim(self.req(key="eval-3000"))
        self.assertFalse(c.get("duplicate"))
        self.assertNotEqual(c["lease"]["id"], a["lease"]["id"])

    def test_idempotency_key_queued(self):
        p = self.pool
        p.claim(self.req(gpus=2, hosts=["ws"]))
        q = p.claim(self.req(gpus=2, hosts=["ws"], wait=True, key="k"))
        self.assertTrue(q["queued"])
        d = p.claim(self.req(gpus=2, hosts=["ws"], wait=True, key="k"))
        self.assertTrue(d["duplicate"])
        self.assertEqual(d["waiter_id"], q["waiter_id"])
        self.assertEqual(len(p.waiters), 1)
        again = p.claim(self.req(gpus=2, hosts=["ws"], wait=True, key="k", waiter_id=q["waiter_id"]))
        self.assertTrue(again["queued"])   # the waiter itself polling is not a duplicate

    def test_lease_env_and_job_id(self):
        p = self.pool
        l = p.claim(self.req(job="J1", git="abc123"))["lease"]
        self.assertEqual(l["env"]["CUDA_DEVICE_ORDER"], "PCI_BUS_ID")
        self.assertEqual(l["job"], "J1")
        self.assertEqual(l["git"], "abc123")
        l2 = p.claim(self.req())["lease"]
        self.assertEqual(l2["job"], l2["id"])

    def test_idle_lease_nudges_its_agent(self):
        p = self.pool
        l = p.claim(self.req(hosts=["ws"], holder="ag", session="A"))["lease"]
        t = time.time()
        p.check_idle(t)
        self.assertEqual(p.inbox("ag", "A")["messages"], [])
        p.leases[l["id"]]["created"] -= gpool.IDLE_WARN + 60
        p.check_idle(t)
        got = p.inbox("ag", "A")["messages"]
        self.assertEqual(len(got), 1)
        self.assertIn(l["id"], got[0]["text"])
        p.check_idle(t + 60)
        self.assertEqual(p.inbox("ag", "A")["messages"], [])   # not repeated right away

    def test_restart_does_not_make_leases_idle(self):
        p = self.pool
        l = p.claim(self.req(hosts=["ws"], holder="ag", session="A"))["lease"]
        p.leases[l["id"]]["created"] -= 3600       # an hour-old lease, but the server just restarted:
        p.boot = time.time()                        # it hasn't seen the GPU's activity, so it must not judge
        self.assertFalse(p.lease_public(p.leases[l["id"]])["idle_warn"])
        p.check_idle(time.time())
        self.assertEqual(p.inbox("ag", "A")["messages"], [])
        p.check_idle(p.boot + gpool.IDLE_WARN + 60)   # 20+ minutes of observed idleness: now it may
        self.assertEqual(len(p.inbox("ag", "A")["messages"]), 1)

    def test_stale_idle_message_not_delivered(self):
        p = self.pool
        l = p.claim(self.req(hosts=["ws"], holder="ag", session="A"))["lease"]
        p.leases[l["id"]]["created"] -= gpool.IDLE_WARN + 60
        p.check_idle(time.time())
        p.release(l["id"], {"reason": "exited(0)", "exit_code": 0})
        self.assertEqual(p.inbox("ag", "A")["messages"], [])   # the lease ended before the agent looked

    def test_lease_succeeded(self):
        ok = gpool.lease_succeeded
        self.assertTrue(ok({"exit_code": 0, "end_reason": "exited(0)"}))
        self.assertFalse(ok({"exit_code": 2, "end_reason": "exited(2)"}))
        self.assertTrue(ok({"end_reason": "released"}))
        self.assertTrue(ok({"end_reason": "Slurm job finished"}))
        self.assertFalse(ok({"end_reason": "preempted"}))
        self.assertFalse(ok({"end_reason": "expired (time is up)"}))
        self.assertEqual(gpool.split_list(["a,b", " c ", ""]), ["a", "b", "c"])

    def test_wait_leases(self):
        p = self.pool
        a = p.claim(self.req())["lease"]["id"]
        b = p.claim(self.req())["lease"]["id"]
        p.release(a, {"reason": "exited(0)", "exit_code": 0})
        p.release(b, {"reason": "exited(1)", "exit_code": 1})

        class FakeClient:
            def get(_, path):
                return {"ok": True, "lease": p.leases[path.rsplit("/", 1)[1]]}
        done = gpool.wait_leases(FakeClient(), [f"{a},{b}"], quiet=True)
        self.assertEqual(set(done), {a, b})
        gpool.wait_leases(FakeClient(), [a], need_ok=True, quiet=True)
        with self.assertRaises(SystemExit):
            gpool.wait_leases(FakeClient(), [a, b], need_ok=True, quiet=True)


class HostAddTest(PoolBase):
    def test_max_gpus_zero_means_watch_only(self):
        pool, client = self.pool, gpool.Client

        class FakeClient:
            def post(_, path, body, owner=False):
                return pool.add_host(body)
        gpool.Client = FakeClient
        argv = sys.argv
        try:
            sys.argv = ["gpool", "host", "add", "big", "--slurm", "--max-gpus", "0", "--sbatch-args=--qos=x", "--as-owner"]
            with contextlib.redirect_stdout(io.StringIO()):
                gpool.main()
        finally:
            gpool.Client, sys.argv = client, argv
        self.assertEqual((pool.hosts["big"]["max_gpus"], pool.hosts["big"]["sbatch_args"]), (0, "--qos=x"))


class YamlTest(unittest.TestCase):
    def test_round_trip(self):
        data = {"revision": "0123456789ab", "a": None, "t": True, "n": 1.5, "i": -3, "empty": {}, "l": [], "words": ["yes", "null", "12", "1e5", "a, b", "#x"],
                "text": "line one\n  indented: yes\n\nlast # not a comment", "tricky": "key: value", "hash": "a #b", "zh": "备注：别用 GPU 2",
                "quote": 'say "hi" \\ it\'s', "tail": "ends with newline\n", "date": "2030-01-02 03:04", "ver": "5090",
                "hosts": {"a-1": {"owner": {"x": [1, 2]}, "k": ""}, "5090": {"k": "- x"}}, "notes": [{"id": "N1", "text": "a\nb"}, {"text": "c"}]}
        text = gpool.yaml_dump(data)
        self.assertEqual(gpool.yaml_load(text), data)
        try:
            import yaml
        except ImportError:
            return
        self.assertEqual(yaml.safe_load(text), data)   # and it is real YAML

    def test_hand_written(self):
        self.assertEqual(gpool.yaml_load("""---
# comment
pool: {}
notes:
- text: 'it''s'   # comment
  scope: global
-   text: >-
      folded
      text
list: [a, "b, c", 3]
'q k': x#y
"""), {"pool": {}, "notes": [{"text": "it's", "scope": "global"}, {"text": "folded text"}], "list": ["a", "b, c", 3], "q k": "x#y"})
        self.assertEqual(gpool.yaml_load("# only a comment\n"), {})

    def test_errors_name_the_line(self):
        for bad, line in (("a: 1\n\tb: 2", 2), ("a: 1\na: 2", 2), ("a: &x 1", 1), ("a:\n    b: 1\n  c: 2", 3), ("a: 1\n  b: 2", 2),
                          ("a: {b: 1}", 1), ("just text", 1), ('a: "open', 1), ("a: [1, 2", 1), ("a: b: c", 1)):
            with self.assertRaises(ValueError, msg=bad) as e:
                gpool.yaml_load(bad)
            self.assertIn(f"line {line}:", str(e.exception), bad)


class ConfigFileTest(PoolBase):
    def edit(self, fn, **kw):
        c = gpool.yaml_load(self.pool.config_export()["yaml"])
        fn(c)
        return self.pool.config_apply(dict({"yaml": gpool.yaml_dump(c)}, **kw))

    def test_unchanged_file_changes_nothing(self):
        self.pool.add_note({"scope": "host", "target": "ws", "text": "two\nlines", "expires": time.time() + 7200})
        before = json.dumps(self.pool.conf, sort_keys=True)
        r = self.edit(lambda c: None)
        self.assertEqual((r["ok"], r["changes"]), (True, []))
        self.assertEqual(json.dumps(self.pool.conf, sort_keys=True), before)
        self.assertNotIn("token", self.pool.config_export()["yaml"].lower())

    def test_apply_dry_run_and_saved(self):
        def fn(c):
            c["pool"]["max_gpus_per_project"] = 3
            c["hosts"]["cluster2"]["max_gpus"] = 1
            c["hosts"]["desktop"]["owner"]["idle_minutes"] = 25
        r = self.edit(fn, dry_run=True)
        self.assertEqual({x["path"] for x in r["changes"]}, {"pool.max_gpus_per_project", "hosts.cluster2.max_gpus", "hosts.desktop.owner.idle_minutes"})
        self.assertEqual(self.pool.hosts["cluster2"]["max_gpus"], 2)
        self.assertTrue(self.edit(fn)["ok"])
        self.assertEqual(self.pool.hosts["cluster2"]["max_gpus"], 1)
        self.assertEqual(self.pool.hosts["desktop"]["owner"]["idle_minutes"], 25)
        saved = json.loads((Path(self.tmp.name) / "conf" / "pool.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["max_gpus_per_project"], 3)

    def test_stale_file_is_refused(self):
        old = self.pool.config_export()["yaml"]
        self.pool.set_policy("cluster2", {"max_gpus": 4})
        r = self.pool.config_apply({"yaml": old})
        self.assertTrue(not r["ok"] and r["stale"])
        self.assertEqual(self.pool.hosts["cluster2"]["max_gpus"], 4)
        self.assertFalse(self.pool.config_apply({"yaml": "pool:\n  lang: en"})["ok"])   # no revision at all
        self.assertTrue(self.pool.config_apply({"yaml": old, "force": True})["ok"])
        self.assertEqual(self.pool.hosts["cluster2"]["max_gpus"], 2)

    def test_one_error_stops_everything(self):
        def fn(c):
            c["hosts"]["ws"]["priority"] = 9
            c["hosts"]["ws"]["typo"] = 1
            c["hosts"]["ws"]["enabled"] = "yes"
            c["hosts"]["ws"]["owner"] = {"idle_minutes": 5}
            c["pool"]["keep_messages_days"] = -1
        r = self.edit(fn)
        self.assertFalse(r["ok"])
        self.assertEqual(len(r["errors"]), 4)
        self.assertNotEqual(self.pool.hosts["ws"]["priority"], 9)

    def test_left_out_stays_and_new_machine(self):
        def fn(c):
            for h in ("ws", "desktop", "cluster1", "cluster2"):
                del c["hosts"][h]
            c["hosts"]["box2"] = {"kind": "local", "lend": True, "owner": {"idle_minutes": 7}}
            c["notes"] = [{"scope": "host", "target": "box2", "text": "new box"}]
            del c["pool"]
        r = self.edit(fn)
        self.assertTrue(r["ok"], r)
        self.assertEqual(set(self.pool.hosts), {"ws", "desktop", "cluster1", "cluster2", "box2"})
        self.assertEqual(self.pool.hosts["box2"]["owner"]["idle_minutes"], 7)
        self.assertEqual(self.pool.conf["owner_name"], "Alice")

    def test_notes_edit_add_delete(self):
        a = self.pool.add_note({"scope": "global", "text": "keep", "expires": time.time() + 7200})["note"]["id"]
        self.pool.add_note({"scope": "global", "text": "drop"})
        exp = self.pool.conf["notes"][0]["expires"]

        def fn(c):
            c["notes"] = [dict(c["notes"][0], text="kept"), {"scope": "gpu", "target": "ws/1", "text": "flaky", "expires": "2099-01-01 08:00"}]
        r = self.edit(fn)
        self.assertEqual(len(r["changes"]), 3, r)
        notes = self.pool.conf["notes"]
        self.assertEqual([(n["scope"], n["text"]) for n in notes], [("global", "kept"), ("gpu", "flaky")])
        self.assertEqual((notes[0]["id"], notes[0]["expires"]), (a, exp))
        for bad in ({"text": ""}, {"scope": "host", "target": "nope", "text": "x"}, {"id": "N404", "text": "x"}, {"text": "x", "expires": "soon"}):
            self.assertFalse(self.edit(lambda c: c["notes"].append(bad))["ok"], bad)
        self.assertEqual(len(self.pool.conf["notes"]), 2)


class UsageTest(PoolBase):
    @staticmethod
    def day(k=0):
        return time.strftime("%Y-%m-%d", time.localtime(time.time() - k * 86400))

    def push(self, host, days):
        e = lambda out, cost: {"in": 1, "out": out, "cw": 0, "cr": 0, "cost": cost}
        return self.pool.usage_report({"host": host, "hostname": host, "days": {d: {m: e(*v) for m, v in ms.items()} for d, ms in days.items()}})

    def test_parse(self):
        row = {"modelName": "m1", "inputTokens": 1, "outputTokens": 2, "cacheCreationTokens": 3, "cacheReadTokens": 4, "cost": 0.5}
        d = gpool.parse_ccusage({"daily": [{"date": "2030-01-02", "modelBreakdowns": [row, dict(row, modelName="m2", cost=0)]}, {"date": "bad"}]})
        self.assertEqual(d, {"2030-01-02": {"m1": {"in": 1, "out": 2, "cw": 3, "cr": 4, "cost": 0.5},
                                            "m2": {"in": 1, "out": 2, "cw": 3, "cr": 4, "cost": 0, "unpriced": True}}})

    def test_claude_dirs(self):
        home, users = Path(self.tmp.name) / "home", Path(self.tmp.name) / "Users"
        for d in (home / ".claude/projects", home / ".claude-work/projects", home / ".claude-empty", users / "alice/.claude/projects"):
            d.mkdir(parents=True)
        (home / ".claude-link").mkdir()
        (home / ".claude-link/projects").symlink_to(home / ".claude/projects")   # two accounts, one history: count it once
        conf, wsl, env = gpool.load_client_conf, gpool.is_wsl, os.environ.pop("CLAUDE_CONFIG_DIR", None)
        try:
            gpool.load_client_conf, gpool.is_wsl = lambda: {}, lambda: False
            self.assertEqual(gpool.claude_dirs(home, users), [str(home / ".claude"), str(home / ".claude-work")])
            gpool.is_wsl = lambda: True   # the Windows side counts too
            self.assertEqual(gpool.claude_dirs(home, users)[2:], [str(users / "alice/.claude")])
            gpool.load_client_conf = lambda: {"claude_dirs": ["/x"]}
            self.assertEqual(gpool.claude_dirs(home, users), ["/x"])
        finally:
            gpool.load_client_conf, gpool.is_wsl = conf, wsl
            if env is not None:
                os.environ["CLAUDE_CONFIG_DIR"] = env

    def test_combined_and_per_machine(self):
        self.assertTrue(self.push("ws", {self.day(): {"m1": (10, 1.0)}, self.day(3): {"m1": (5, 0.5), "m2": (1, 9.0)}, self.day(50): {"m1": (7, 7.0)}})["ok"])
        self.assertTrue(self.push("laptop", {self.day(): {"m1": (20, 2.0)}})["ok"])   # need not be a machine in the pool
        v = self.pool.usage_view(30)
        self.assertAlmostEqual(v["all"]["total"]["cost"], 12.5)
        self.assertAlmostEqual(v["all"]["today"]["cost"], 3.0)
        self.assertAlmostEqual(v["hosts"]["ws"]["total"]["cost"], 10.5)
        self.assertEqual(v["all"]["models"]["m1"]["out"], 35)
        self.assertAlmostEqual(self.pool.usage_view(0)["all"]["total"]["cost"], 19.5)
        again = gpool.Pool(Path(self.tmp.name) / "conf", Path(self.tmp.name) / "state")   # survives a restart
        self.assertEqual(again.usage_view(30)["all"], v["all"])
        self.assertTrue(self.pool.usage_forget("laptop")["ok"])
        self.assertEqual(list(self.pool.usage_view(0)["hosts"]), ["ws"])

    def test_repeat_replaces_and_fuller_day_stays(self):
        self.push("ws", {self.day(1): {"m1": (10, 1.0)}})
        self.push("ws", {self.day(1): {"m1": (30, 3.0)}})
        self.push("ws", {self.day(1): {"m1": (2, 0.2)}})   # old transcripts were cleaned up on that machine
        self.assertAlmostEqual(self.pool.usage_view(7)["all"]["total"]["cost"], 3.0)

    def test_bad_reports(self):
        for days in (None, {"yesterday": {}}, {self.day(): {"m": "x"}}, {self.day(): {"m": {"in": "many"}}}):
            self.assertFalse(self.pool.usage_report({"host": "ws", "days": days})["ok"], days)
        self.assertEqual(self.pool.usage, {})


class PruneMessagesTest(PoolBase):
    def msg(self, mid, age_h, by="gpool", auto="idle", target="ws", **kw):
        self.pool.messages.append(dict({"id": mid, "ts": time.time() - age_h * 3600, "by": by, "auto": auto if by == "gpool" else None, "scope": "host",
                                        "target": target, "text": mid, "delivered": {}, "replies": [], "recipients": []}, **kw))

    def test_prune(self):
        self.msg("own-old", 8 * 24, by="Alice")
        self.msg("auto-old", 30, target="desktop")
        self.msg("own", 30, by="Alice")
        self.msg("answered", 9, replies=[{"holder": "a", "text": "ok", "ts": 0}])
        self.msg("replaced", 8)
        self.msg("latest", 2)
        self.msg("other", 1, target="cluster1")
        self.assertTrue(self.pool.prune_messages(time.time()))
        self.assertEqual([m["id"] for m in self.pool.messages], ["own", "answered", "latest", "other"])
        self.assertFalse(self.pool.prune_messages(time.time()))
        self.assertEqual(self.pool.delete_messages(auto=True)["deleted"], 3)
        self.assertEqual(self.pool.delete_messages(ids=["own"])["deleted"], 1)


class HttpTest(unittest.TestCase):
    """Auth: reads and writes need a token; the agent token cannot change modes/policies; ?token= becomes an HttpOnly cookie."""

    def setUp(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.pool = make_pool(d)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), gpool.make_handler(self.pool))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.ur = urllib.request

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def call(self, path, body=None, token=None, cookie=None):
        req = self.ur.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                              method="GET" if body is None else "POST")
        if token:
            req.add_header("X-Gpool-Token", token)
        if cookie:
            req.add_header("Cookie", cookie)
        try:
            with self.ur.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"null")
        except self.ur.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def test_config_and_usage_auth(self):
        own, ag = self.pool.server_conf["token"], self.pool.server_conf["agent_token"]
        code, r = self.call("/api/config", token=ag)   # agents may read the settings, not change them
        self.assertEqual(code, 200)
        self.assertEqual(self.call("/api/config")[0], 401)
        self.assertEqual(self.call("/api/config", {"yaml": r["yaml"]}, token=ag)[0], 403)
        self.assertTrue(self.call("/api/config", {"yaml": r["yaml"]}, token=own)[1]["ok"])
        self.assertTrue(self.call("/api/usage", {"host": "ws", "days": {}}, token=ag)[1]["ok"])
        self.assertEqual(self.call("/api/usage?days=7", token=ag)[0], 200)
        self.assertEqual(self.call("/api/usage/forget", {"host": "ws"}, token=ag)[0], 403)
        self.assertEqual(self.call("/api/messages/delete", {"auto": True}, token=ag)[0], 403)

    def test_auth(self):
        own, ag = self.pool.server_conf["token"], self.pool.server_conf["agent_token"]
        self.assertEqual(self.call("/api/ping")[0], 200)
        self.assertEqual(self.call("/api/status")[0], 401)
        self.assertEqual(self.call("/api/status", token=ag)[0], 200)
        self.assertEqual(self.call("/api/history", token=ag)[0], 200)
        self.assertEqual(self.call("/api/hosts/5090/mode", {"mode": "lent"}, token=ag)[0], 403)
        self.assertEqual(self.call("/api/hosts/5090/mode", {"mode": "lent"}, token=own)[0], 200)
        self.assertEqual(self.call("/api/status", cookie=f"gpool_token={own}")[1]["role"], "owner")
        self.assertEqual(self.call("/api/status", cookie="gpool_token=wrong")[0], 401)

    def test_owner_only_and_inbox_header(self):
        own, ag = self.pool.server_conf["token"], self.pool.server_conf["agent_token"]
        self.assertEqual(self.call("/api/notes", {"text": "x"}, token=ag)[0], 403)
        self.assertEqual(self.call("/api/messages", {"text": "x"}, token=ag)[0], 403)
        self.assertTrue(self.call("/api/notes", {"text": "pool-wide note"}, token=own)[1]["ok"])
        req = self.ur.Request(self.base + "/api/status")
        req.add_header("X-Gpool-Token", ag)
        req.add_header("X-Gpool-Holder", "bot")
        req.add_header("X-Gpool-Session", "SS")
        with self.ur.urlopen(req, timeout=5) as r:
            self.assertIsNone(r.headers.get("X-Gpool-Inbox"))
        self.assertTrue(self.call("/api/messages", {"scope": "global", "text": "hi"}, token=own)[1]["ok"])
        with self.ur.urlopen(req, timeout=5) as r:
            self.assertEqual(r.headers.get("X-Gpool-Inbox"), "1")
        code, r = self.call("/api/inbox", {"holder": "bot", "session": "SS"}, token=ag)
        self.assertEqual([m["text"] for m in r["messages"]], ["hi"])
        self.assertEqual(self.call("/api/gpu/ws/0", token=ag)[0], 200)
        self.assertEqual(self.call("/api/stats", token=ag)[0], 200)

    def test_token_link_sets_cookie(self):
        import http.client
        own = self.pool.server_conf["token"]
        c = http.client.HTTPConnection(*self.srv.server_address)
        c.request("GET", f"/?token={own}")
        r = c.getresponse()
        self.assertEqual(r.status, 302)
        self.assertEqual(r.getheader("Location"), "/")
        ck = r.getheader("Set-Cookie")
        self.assertIn("HttpOnly", ck)
        self.assertIn("SameSite=Strict", ck)

    def login(self, secret):
        import http.client
        c = http.client.HTTPConnection(*self.srv.server_address)
        c.request("POST", "/api/login", body=json.dumps({"password": secret}), headers={"Content-Type": "application/json"})
        r = c.getresponse()
        return r.status, r.getheader("Set-Cookie"), json.loads(r.read() or b"null")

    def test_password_login(self):
        own, ag = self.pool.server_conf["token"], self.pool.server_conf["agent_token"]
        self.assertIs(self.call("/api/status", token=own)[1]["password_set"], False)
        self.assertEqual(self.call("/api/password", {"password": "longenough"}, token=ag)[0], 403)   # owner only
        self.assertFalse(self.call("/api/password", {"password": "short"}, token=own)[1]["ok"])
        self.assertTrue(self.call("/api/password", {"password": "correct horse"}, token=own)[1]["ok"])
        saved = json.loads(self.pool.server_conf_path.read_text())
        self.assertNotIn("correct horse", json.dumps(saved))           # only a salted hash is stored
        self.assertIn("hash", saved["password"])
        self.assertIs(self.call("/api/status", token=own)[1]["password_set"], True)
        self.assertIsNone(self.call("/api/status", token=ag)[1]["password_set"])   # agents don't learn about it
        code, cookie, _ = self.login("wrong password")
        self.assertEqual((code, cookie), (401, None))
        code, cookie, body = self.login("correct horse")
        self.assertEqual((code, body["role"]), (200, "owner"))
        self.assertIn("HttpOnly", cookie)
        self.assertEqual(self.call("/api/status", cookie=cookie.split(";")[0])[1]["role"], "owner")
        self.assertEqual(self.login(f"  {ag}\n")[2]["role"], "agent")     # tokens still work, pasted with spaces
        self.assertTrue(self.call("/api/password", {"password": ""}, token=own)[1]["ok"])
        self.assertEqual(self.login("correct horse")[0], 401)             # removed

    def test_login_rate_limit(self):
        own = self.pool.server_conf["token"]
        self.call("/api/password", {"password": "correct horse"}, token=own)
        for _ in range(gpool.LOGIN_FAILS):
            self.assertEqual(self.login("guess")[0], 401)
        self.assertEqual(self.login("correct horse")[0], 429)            # locked out for a while, even when right


class ParseTest(unittest.TestCase):
    def test_gres(self):
        self.assertEqual(gpool.parse_gres("gres/gpu:2"), 2)
        self.assertEqual(gpool.parse_gres("gres/gpu:4090:3"), 3)
        self.assertEqual(gpool.parse_gres("N/A"), 0)
        self.assertEqual(gpool.parse_sbatch_gpus(["--gres=gpu:2", "x.sh"]), 2)
        self.assertEqual(gpool.parse_sbatch_gpus(["--gpus=4090:3", "x.sh"]), 3)
        self.assertIsNone(gpool.parse_sbatch_gpus(["--time=1:00:00", "x.sh"]))

    def test_slurm_times(self):
        self.assertEqual(gpool.parse_limit("2:50:00"), 10200)
        self.assertEqual(gpool.parse_limit("1-00:00:00"), 86400)
        self.assertEqual(gpool.parse_limit("40:00"), 2400)
        self.assertIsNone(gpool.parse_limit("UNLIMITED"))
        self.assertEqual(gpool.parse_slurm_time("1970-01-01T04:00:00", 4), 0)
        self.assertIsNone(gpool.parse_slurm_time("N/A"))

    def test_gpus_line(self):
        m = gpool.GPUS_LINE.match("  1    100%   22504/24564     68C     299W   job 2797 (alice)")
        self.assertEqual(m.group(7), "job 2797 (alice)")

    def test_nvidia_smi_csv_and_tz(self):
        g = gpool.parse_gpu_lines("0, 87, 20480, 24564, 65, 300.5, NVIDIA GeForce RTX 4090\n"
                                  "  1    100%   22504/24564     68C     299W   job 2797 (alice)\n")
        self.assertEqual([x["index"] for x in g], [0, 1])
        self.assertEqual(g[0]["model"], "RTX 4090")
        self.assertEqual(g[0]["power"], 300)
        self.assertEqual(g[1]["user"], "alice")
        self.assertEqual(gpool.parse_tz("+0400"), 4)
        self.assertEqual(gpool.parse_tz("-0530"), -5.5)
        self.assertIsNone(gpool.parse_tz("junk"))
        sc = gpool.slurm_script({"partition": "gpu", "disk_path": "/scratch"})
        self.assertIn("squeue -h -p gpu", sc)
        self.assertIn("/scratch", sc)

    def test_guess_gpu_name(self):
        self.assertEqual(gpool.guess_gpu_name("cluster1 · 4× RTX 4090 24GB (Slurm)"), "RTX 4090")
        self.assertEqual(gpool.guess_gpu_name("big · 8× A100 80GB"), "A100")
        self.assertEqual(gpool.guess_gpu_name("lab-01 · 2× RTX 3090 Ti"), "RTX 3090 Ti")
        self.assertEqual(gpool.guess_gpu_name("no model here"), "")

    def test_tr(self):
        old = gpool.LANG
        try:
            gpool.set_lang("zh_CN.UTF-8")
            self.assertEqual(gpool.tr("a", "甲"), "甲")
            gpool.set_lang("en")
            self.assertEqual(gpool.tr("a", "甲"), "a")
        finally:
            gpool.set_lang(old)


class SetupTest(unittest.TestCase):
    """Things a new user hits first: an empty pool, machines joining on their own, `host add`, `config`, `join`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        gpool.set_lang("en")
        self.tmp.cleanup()

    def test_empty_pool_and_auto_add(self):
        p = gpool.Pool(self.d / "conf", self.d / "state")
        self.assertEqual(p.hosts, {})
        self.assertFalse(p.claim({"gpus": 1, "kinds": ["local"], "holder": "t"})["ok"])
        r = p.node_report_in({"hostname": "Lab-Box.local", "gpus": [gpu(0, name="RTX 3090", total=24576),
                                                                    gpu(1, name="RTX 3090", total=24576)]})
        self.assertTrue(r["ok"])
        self.assertIn("lab-box.local", p.hosts)
        self.assertIn("2× RTX 3090 24GB", p.hosts["lab-box.local"]["label"])
        self.assertTrue(p.claim({"gpus": 2, "kinds": ["local"], "holder": "t"})["ok"])
        r = p.node_report_in({"hostname": "gamer", "lend": True, "gpus": [gpu(0)]})
        self.assertTrue(p.hosts["gamer"]["preemptible"])
        self.assertIn("owner", p.hosts["gamer"])
        saved = json.loads((self.d / "conf" / "pool.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(saved["hosts"]), ["gamer", "lab-box.local"])

    def test_auto_add_off(self):
        p = gpool.Pool(self.d / "conf", self.d / "state")
        p.set_pool({"auto_add_nodes": "false"})
        self.assertFalse(p.node_report_in({"hostname": "x", "gpus": [gpu(0)]})["ok"])

    def test_add_remove_lend(self):
        p = gpool.Pool(self.d / "conf", self.d / "state")
        self.assertTrue(p.add_host({"name": "hpc", "kind": "slurm", "ssh": "hpc-login", "gpus_total": "8", "gpu_mem_gb": "80",
                                    "max_gpus": "4", "yield_to": "bob,carol", "slurm_user": "lab", "shared_account": True,
                                    "sbatch_args": "--qos=q"})["ok"])
        h = p.hosts["hpc"]
        self.assertEqual((h["slurm_user"], h["shared_account"], h["sbatch_args"]), ("lab", True, "--qos=q"))
        self.assertEqual((h["ssh"], h["gpus_total"], h["gpu_mem_gb"], h["max_gpus"], h["yield_to"]),
                         ("hpc-login", 8, 80.0, 4, ["bob", "carol"]))
        self.assertFalse(p.add_host({"name": "hpc"})["ok"])                  # duplicate
        self.assertFalse(p.add_host({"name": "x", "kind": "cloud"})["ok"])   # unknown kind
        self.assertTrue(p.add_host({"name": "box"})["ok"])
        self.assertTrue(p.set_policy("box", {"lend": "on"})["ok"])
        self.assertTrue(p.hosts["box"]["preemptible"])
        self.assertTrue(p.set_policy("box", {"lend": "off"})["ok"])
        self.assertNotIn("owner", p.hosts["box"])
        self.assertFalse(p.set_policy("hpc", {"lend": "on"})["ok"])          # Slurm can't be lent
        p.node_report_in({"host": "box", "gpus": [gpu(0)]})
        lid = p.claim({"gpus": 1, "kinds": ["local"], "holder": "t"})["lease"]["id"]
        self.assertTrue(p.remove_host("box")["ok"])
        self.assertNotIn(p.leases[lid]["status"], gpool.ACTIVE)
        self.assertNotIn("box", p.hosts)

    def test_pool_settings_and_lang(self):
        p = gpool.Pool(self.d / "conf", self.d / "state")
        self.assertEqual(p.owner_name(), "owner")
        self.assertTrue(p.set_pool({"lang": "zh", "owner_name": "Dana"})["ok"])
        self.assertEqual(gpool.LANG, "zh")
        self.assertEqual(p.snapshot("owner")["owner_name"], "Dana")
        self.assertFalse(p.set_pool({"lang": "fr"})["ok"])
        self.assertFalse(p.set_pool({"nothing": 1})["ok"])
        p2 = gpool.Pool(self.d / "conf", self.d / "state")
        self.assertEqual(p2.conf["lang"], "zh")

    def test_join_and_installer_endpoints(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        p = gpool.Pool(self.d / "conf", self.d / "state")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), gpool.make_handler(p))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"

        def get(path, tok=None):
            req = urllib.request.Request(base + path)
            if tok:
                req.add_header("X-Gpool-Token", tok)
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, r.read(), r.headers
            except urllib.error.HTTPError as e:
                return e.code, e.read(), e.headers
        try:
            own, ag = p.server_conf["token"], p.server_conf["agent_token"]
            self.assertEqual(get("/api/join", ag)[0], 403)
            code, body, hdr = get("/api/join", own)
            self.assertEqual(code, 200)
            j = json.loads(body)
            self.assertEqual({it["id"] for it in j["items"]}, {"node", "desktop", "client", "slurm"})
            node = next(it for it in j["items"] if it["id"] == "node")["cmd"]
            self.assertIn(ag, node)
            self.assertNotIn(own, node)                                      # only the desktop line carries the owner token
            self.assertEqual(hdr.get("X-Gpool-Lang"), "en")
            code, body, _ = get("/install.sh")
            self.assertEqual(code, 200)
            self.assertTrue(body.startswith(b"#!"))
            code, body, _ = get("/dl/gpool.tar.gz")
            self.assertEqual(code, 200)
            import io
            import tarfile
            names = tarfile.open(fileobj=io.BytesIO(body)).getnames()
            self.assertIn("gpool/gpool.py", names)
            self.assertFalse([n for n in names if "test" in n or ".git/" in n])
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
