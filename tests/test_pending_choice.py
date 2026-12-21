#!/usr/bin/env python3
"""离线自测：选择器新建 tab 的 pending-choice 交接流程。"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
AUTORUN = REPO / "autorun.py"

FAKE_HERDR = r'''#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
log = os.environ.get("FAKE_HERDR_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(args, ensure_ascii=False) + "\n")
tab_id = os.environ.get("FAKE_HERDR_TAB_ID", "tab-picker-1")
pane_id = "pane-" + tab_id
if args[:2] == ["tab", "create"]:
    if os.environ.get("FAKE_HERDR_TAB_CREATE_FAIL") == "1":
        sys.stderr.write("fake tab create failed\n")
        sys.exit(1)
    print(json.dumps({"result": {"tab": {"tab_id": tab_id}, "root_pane": {"pane_id": pane_id}}}))
elif args[:2] == ["pane", "list"]:
    print(json.dumps({"result": {"panes": [{"pane_id": pane_id, "tab_id": tab_id,
                                             "workspace_id": "ws-1", "cwd": "/tmp/fake-cwd"}]}}))
elif args[:2] == ["pane", "process-info"]:
    print(json.dumps({"result": {"process_info": {"shell_pid": 123,
                                                  "foreground_process_group_id": 123}}}))
elif args[:2] == ["pane", "get"]:
    print(json.dumps({"result": {"pane": {"pane_id": pane_id}}}))
elif args[:2] == ["pane", "run"]:
    print(json.dumps({"ok": True}))
elif args[:2] == ["workspace", "list"]:
    print(json.dumps({"result": {"workspaces": []}}))
elif args[:2] == ["agent", "start"]:
    print(json.dumps({"ok": True}))
else:
    print(json.dumps({"result": {}}))
'''

CONFIG = '''enabled = true
new_workspace = "skip"
picker = "builtin"

[default]
mode = "agent"
kind = "hermes"
agent_args = ["--tui"]
ready_timeout_ms = 100

[[rules]]
name = "cwd-rule"
cwd_glob = "*"
mode = "command"
command = "echo RULE_CMD"
'''


def event_json(tab_id, number=2):
    return json.dumps({
        "event": "tab.created",
        "data": {
            "type": "tab_created",
            "tab": {
                "tab_id": tab_id,
                "workspace_id": "ws-1",
                "label": "",
                "number": number,
            },
        },
    }, ensure_ascii=False)


class Case:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="tab-autorun-test-")
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.config = self.root / "config"
        self.log = self.root / "herdr.log"
        self.herdr = self.root / "fake-herdr"
        self.state.mkdir()
        self.config.mkdir()
        (self.config / "config.toml").write_text(CONFIG, encoding="utf-8")
        self.herdr.write_text(FAKE_HERDR, encoding="utf-8")
        self.herdr.chmod(0o755)

    def env(self, extra=None):
        env = os.environ.copy()
        for key in (
            "HERDR_PLUGIN_EVENT_JSON",
            "HERDR_ACTIVE_TAB_ID",
            "HERDR_TAB_ID",
            "HERDR_ACTIVE_WORKSPACE_ID",
            "HERDR_WORKSPACE_ID",
            "HERDR_ACTIVE_PANE_CWD",
            "FAKE_HERDR_TAB_CREATE_FAIL",
        ):
            env.pop(key, None)
        env.update({
            "HERDR_PLUGIN_STATE_DIR": str(self.state),
            "HERDR_PLUGIN_CONFIG_DIR": str(self.config),
            "HERDR_BIN_PATH": str(self.herdr),
            "FAKE_HERDR_LOG": str(self.log),
            "FAKE_HERDR_TAB_ID": "tab-picker-1",
        })
        if extra:
            env.update(extra)
        return env

    def calls(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def clear_calls(self):
        if self.log.exists():
            self.log.unlink()

    def run(self, args, extra_env=None, expect_rc=0):
        proc = subprocess.run(
            [sys.executable, str(AUTORUN), *args],
            capture_output=True, text=True, env=self.env(extra_env), timeout=30,
        )
        assert proc.returncode == expect_rc, (
            f"args={args} rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
        )
        return proc


def test_new_only_creates_tab_and_writes_pending():
    c = Case()
    c.run(["--new", "hermes"])
    calls = c.calls()
    assert calls == [["tab", "create", "--focus"]], calls
    pending = c.state / "pending-choice.json"
    assert pending.exists()
    data = json.loads(pending.read_text(encoding="utf-8"))
    assert data["label"] == "hermes", data
    assert isinstance(data["ts"], (int, float)) and abs(time.time() - data["ts"]) < 5, data
    assert not list(c.state.glob("pending-choice.json.*")), "临时文件没清理"
    print("PASS --new 只调用一次 tab create --focus 并写入 pending-choice")


def test_event_consumes_pending_and_inherits_agent_args():
    c = Case()
    c.run(["--new", "hermes"])
    c.clear_calls()
    proc = c.run(["--event"], extra_env={
        "HERDR_PLUGIN_EVENT_JSON": event_json("tab-picker-1"),
        "FAKE_HERDR_TAB_ID": "tab-picker-1",
    })
    assert not (c.state / "pending-choice.json").exists(), "pending-choice 未消费"
    assert not list(c.state.glob("pending-choice.json.*")), "消费临时文件没清理"
    assert "选择器指定" in proc.stdout, proc.stdout
    calls = c.calls()
    agent_calls = [call for call in calls if call[:2] == ["agent", "start"]]
    assert len(agent_calls) == 1, calls
    ac = agent_calls[0]
    assert ac[ac.index("--kind") + 1] == "hermes", ac
    assert ac[ac.index("--pane") + 1] == "pane-tab-picker-1", ac
    assert ac[-2:] == ["--", "--tui"], ac
    assert ac[2].startswith("hermes-"), ac
    assert not any(call[:2] == ["pane", "run"] for call in calls), calls
    print("PASS --event 命中 pending-choice，按 choice kind/agent_args 执行且跳过 cwd 规则")

    c.clear_calls()
    proc2 = c.run(["--event"], extra_env={
        "HERDR_PLUGIN_EVENT_JSON": event_json("tab-picker-1"),
        "FAKE_HERDR_TAB_ID": "tab-picker-1",
    })
    assert "选择器指定" not in proc2.stdout, proc2.stdout
    calls2 = c.calls()
    assert not any(call[:2] == ["agent", "start"] for call in calls2), calls2
    print("PASS 第二次事件不再命中 pending-choice")


def test_expired_pending_choice_ignored():
    c = Case()
    pending = c.state / "pending-choice.json"
    pending.write_text(
        json.dumps({"label": "hermes", "ts": time.time() - 31}),
        encoding="utf-8",
    )
    proc = c.run(["--event"], extra_env={
        "HERDR_PLUGIN_EVENT_JSON": event_json("tab-expired"),
        "FAKE_HERDR_TAB_ID": "tab-expired",
    })
    assert not pending.exists(), "过期 pending-choice 未清理"
    assert "选择器指定" not in proc.stdout, proc.stdout
    assert "超过 30s" in proc.stdout, proc.stdout
    calls = c.calls()
    assert any(
        call[:2] == ["pane", "run"] and call[2] == "pane-tab-expired" and "RULE_CMD" in call[3]
        for call in calls
    ), calls
    assert not any(call[:2] == ["agent", "start"] for call in calls), calls
    print("PASS pending-choice 过期(>30s)不生效并清理")


def test_event_without_pending_uses_original_rule():
    c = Case()
    proc = c.run(["--event"], extra_env={
        "HERDR_PLUGIN_EVENT_JSON": event_json("tab-normal"),
        "FAKE_HERDR_TAB_ID": "tab-normal",
    })
    assert "选择器指定" not in proc.stdout, proc.stdout
    assert "cwd-rule" in proc.stdout, proc.stdout
    calls = c.calls()
    assert any(
        call[:2] == ["pane", "run"] and call[2] == "pane-tab-normal" and "RULE_CMD" in call[3]
        for call in calls
    ), calls
    assert not any(call[:2] == ["agent", "start"] for call in calls), calls
    print("PASS 没有 pending-choice 时 --event 仍走原规则")


def test_tab_create_failure_clears_pending():
    c = Case()
    c.run(["--new", "hermes"], extra_env={"FAKE_HERDR_TAB_CREATE_FAIL": "1"}, expect_rc=1)
    assert not (c.state / "pending-choice.json").exists(), "tab create 失败后 pending-choice 未清理"
    assert not list(c.state.glob("pending-choice.json.*")), "临时文件没清理"
    print("PASS tab create 失败时清理 pending-choice")


def test_picker_overrides_initial_tab_skip():
    c = Case()
    c.run(["--new", "hermes"])
    c.clear_calls()
    proc = c.run(["--event"], extra_env={
        "HERDR_PLUGIN_EVENT_JSON": event_json("tab-first", number=1),
        "FAKE_HERDR_TAB_ID": "tab-first",
    })
    assert "选择器指定" in proc.stdout, proc.stdout
    assert any(call[:2] == ["agent", "start"] for call in c.calls()), c.calls()
    print("PASS 选择器指定的 tab 不受初始 tab 跳过逻辑影响")


def test_initial_tab_still_skipped_without_picker():
    c = Case()
    proc = c.run(["--event"], extra_env={
        "HERDR_PLUGIN_EVENT_JSON": event_json("tab-first-normal", number=1),
        "FAKE_HERDR_TAB_ID": "tab-first-normal",
    })
    assert "选择器指定" not in proc.stdout, proc.stdout
    assert not c.calls(), c.calls()
    print("PASS 普通事件的首个 tab 仍按 new_workspace=skip 跳过")


def test_cli_surfaces_preserved():
    c = Case()
    proc = c.run(["--choices"])
    assert "hermes\tagent:hermes" in proc.stdout, proc.stdout
    assert "opencode\tagent:opencode" in proc.stdout, proc.stdout
    assert "shell\tshell" in proc.stdout, proc.stdout
    proc = c.run(["--picker-mode"], extra_env={"TAB_AUTORUN_PICKER": "builtin"})
    assert proc.stdout.strip() == "builtin", proc.stdout
    print("PASS --choices / --picker-mode 保持可用")


if __name__ == "__main__":
    test_new_only_creates_tab_and_writes_pending()
    test_event_consumes_pending_and_inherits_agent_args()
    test_expired_pending_choice_ignored()
    test_event_without_pending_uses_original_rule()
    test_tab_create_failure_clears_pending()
    test_picker_overrides_initial_tab_skip()
    test_initial_tab_still_skipped_without_picker()
    test_cli_surfaces_preserved()
    print("ALL PASS")
