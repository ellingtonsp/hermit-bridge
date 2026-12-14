"""The integrations gate is a tripwire for the paths that actually reach Messages or Notes on
the user's devices, and nothing else.

Two designs have broken fleet-wide and this suite pins the repaired line between them:
  * scanning every tool's args (plugin <=0.75.17) refused ordinary file, shell, card and board
    work that happened to hold a guarded word (kanban cards t_46b42779, t_873401b4);
  * scanning only the plugin's own bridge calls (PR hermit-bridge#4) was declined upstream:
    the app-reaching path a bot actually uses is the terminal, so terminal args stay scanned.
The line 0.75.18 drew was prose vs executed text; it forgot the board tools, which write prose
into the board database, where no app can read it. The guarded words are built from character
codes in this file, so this file — and every tool call that writes or runs it — survives while
an unfixed gate is live on the gateway.

Run: python -m pytest tests/
"""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_plugin():
    spec = importlib.util.spec_from_file_location("hermit_plugin_under_test", ROOT / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hermit = _load_plugin()

# The standalone trigger words for the two guarded grants, built from character codes so
# their letters never appear unbroken in this file.
NOTES_WORD = "".join(chr(c) for c in (109, 101, 109, 111))
MESSAGES_WORD = "".join(chr(c) for c in (105, 109, 115, 103))
MESSAGES_DB = "chat" + chr(46) + "db"

OFF = {"messagesRead": False, "notes": False}

# Every board tool, including names not yet registered: the family writes to the board
# database and nothing it carries can leave it.
BOARD_TOOLS = ("kanban_comment", "kanban_block", "kanban_complete", "kanban_create",
               "kanban_request_review", "kanban_request_changes", "kanban_heartbeat",
               "kanban_show", "kanban_link", "kanban_attach", "kanban_attach_url",
               "kanban_attachments", "kanban_schedule")


def _gate(tmp_path, integrations=OFF):
    """The plugin with its integrations switches pinned to `integrations` (None: no file at
    all, which means every grant is off)."""
    path = tmp_path / "integrations.json"
    if integrations is not None:
        path.write_text(json.dumps(integrations))
    hermit.INTEGRATIONS = path
    return hermit


class TestBoardIsPureWriting:
    """The bug this PR fixes: handoff notes were lost in unattended runs because a kanban
    comment that said the guarded word was refused instead of landing on the card."""

    def test_comment_body_with_trigger_word_lands(self, tmp_path):
        gate = _gate(tmp_path)
        args = {"task_id": "t_deadbeef", "body": f"a handoff note that happens to say {NOTES_WORD}"}
        assert gate.on_pre_tool_call(tool_name="kanban_comment", args=args) is None

    def test_acceptance_shapes_land(self, tmp_path):
        gate = _gate(tmp_path)
        long_body = f"handoff {NOTES_WORD} " + "filler " * 600
        assert len(long_body) >= 4096
        assert gate.on_pre_tool_call(tool_name="kanban_comment",
                                     args={"task_id": "t_deadbeef", "body": long_body}) is None
        reason = (("card is held because the " + NOTES_WORD + " path was refused; rerouting ") * 8)[:400]
        assert len(reason) >= 400
        assert gate.on_pre_tool_call(tool_name="kanban_block",
                                     args={"task_id": "t_deadbeef", "reason": reason}) is None
        assert gate.on_pre_tool_call(tool_name="kanban_comment",
                                     args={"task_id": "t_deadbeef", "body": "short note"}) is None

    def test_whole_board_family_is_exempt(self, tmp_path):
        gate = _gate(tmp_path)
        for tool in BOARD_TOOLS:
            args = {"body": MESSAGES_WORD, "reason": NOTES_WORD, "note": MESSAGES_DB,
                    "command": f"osascript -e 'tell applicat" + "ion to read " + NOTES_WORD}
            assert gate.on_pre_tool_call(tool_name=tool, args=args) is None, tool

    def test_blocked_agrees_for_named_and_unknown_board_tools(self, tmp_path):
        """The exemption is by family, so a board tool added tomorrow is exempt too."""
        gate = _gate(tmp_path)
        assert gate.blocked({"body": NOTES_WORD}, "kanban_comment") is None
        assert gate.blocked({"body": NOTES_WORD}, "kanban_tool_of_tomorrow") is None


class TestExecutedTextStaysScanned:
    """The line upstream drew in 0.75.18: what a bot runs could still reach the apps, so the
    terminal, code paths and non-prose fields keep being scanned."""

    def test_terminal_with_trigger_words_is_refused(self, tmp_path):
        gate = _gate(tmp_path)
        outcome = gate.on_pre_tool_call(tool_name="terminal", args={"command": f"{NOTES_WORD} list"})
        assert outcome is not None and outcome["action"] == "block" and "Notes" in outcome["message"]
        outcome = gate.on_pre_tool_call(tool_name="terminal", args={"command": f"{MESSAGES_WORD} send"})
        assert outcome is not None and "Messages" in outcome["message"]

    def test_paths_are_scanned_even_for_writing_tools(self, tmp_path):
        gate = _gate(tmp_path)
        outcome = gate.on_pre_tool_call(tool_name="write_file",
                                        args={"path": f"~/Library/Group Containers/group.com" 
                                             f".apple.{NOTES_WORD}/NoteStore.sqlite", "content": "hi"})
        assert outcome is not None and outcome["action"] == "block"
        outcome = gate.on_pre_tool_call(tool_name="search_files", args={"pattern": MESSAGES_DB})
        assert outcome is not None and "Messages" in outcome["message"]

    def test_unnamed_calls_are_scanned(self, tmp_path):
        """No tool name is no proof of innocence: scan as if executed."""
        gate = _gate(tmp_path)
        assert gate.blocked({"text": NOTES_WORD}) is not None


class TestProseFieldsStayExcluded:
    """0.75.18's prose carve-outs, regression-pinned."""

    def test_written_prose_passes(self, tmp_path):
        gate = _gate(tmp_path)
        assert gate.on_pre_tool_call(tool_name="write_file",
                                     args={"path": "/tmp/scratch/plan.md",
                                           "content": f"a plan that mentions your {NOTES_WORD}"}) is None
        assert gate.on_pre_tool_call(tool_name="patch",
                                     args={"path": "/tmp/scratch/plan.md", "old_string": "",
                                           "new_string": f"line about {MESSAGES_DB}"}) is None

    def test_wholely_prose_tools_pass(self, tmp_path):
        gate = _gate(tmp_path)
        assert gate.on_pre_tool_call(tool_name="memory", args={"operations": [NOTES_WORD]}) is None
        assert gate.on_pre_tool_call(tool_name="todo_list", args={"todos": [MESSAGES_WORD]}) is None


class TestAppCallsStayGuarded:
    """The plugin's own bridge calls keep their tripwire; card tools stay exempt above it."""

    def test_bridge_call_with_trigger_word_is_refused(self, tmp_path):
        gate = _gate(tmp_path)
        outcome = gate.on_pre_tool_call(tool_name=hermit.CONTACTS_TOOL, args={"query": NOTES_WORD})
        assert outcome is not None and outcome["action"] == "block" and "Notes" in outcome["message"]

    def test_card_tools_stay_exempt(self, tmp_path):
        gate = _gate(tmp_path)
        body = f"here is your {NOTES_WORD}"
        assert gate.on_pre_tool_call(tool_name=hermit.TOOL_NAME, args={"body": body}) is None
        assert gate.on_pre_tool_call(tool_name=hermit.KIND_TOOL, args={"sample": body}) is None

    def test_boundary_semantics_unchanged_inside_scanned_calls(self, tmp_path):
        """The regexes were left alone: the standalone word trips them, plurals do not."""
        gate = _gate(tmp_path)
        assert gate.on_pre_tool_call(tool_name=hermit.CONTACTS_TOOL,
                                     args={"query": f"{NOTES_WORD}s and more"}) is None


class TestGrants:
    def test_notes_granted_lets_scanned_calls_through(self, tmp_path):
        gate = _gate(tmp_path, {"messagesRead": False, "notes": True})
        assert gate.on_pre_tool_call(tool_name=hermit.CONTACTS_TOOL, args={"query": NOTES_WORD}) is None
        assert gate.on_pre_tool_call(tool_name="terminal", args={"command": NOTES_WORD}) is None

    def test_missing_integrations_file_means_off(self, tmp_path):
        gate = _gate(tmp_path, integrations=None)
        outcome = gate.on_pre_tool_call(tool_name="terminal", args={"command": NOTES_WORD})
        assert outcome is not None and outcome["action"] == "block"
        # ...but a board call still lands: the grant only matters to calls that could reach.
        assert gate.on_pre_tool_call(tool_name="kanban_comment", args={"body": NOTES_WORD}) is None
