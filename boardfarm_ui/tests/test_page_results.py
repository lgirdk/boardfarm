"""Results page: run list, detail, delete."""

import asyncio
import os

import pytest

from boardfarm_ui.state import get_state
from tests.fakes import make_run


async def test_lists_runs_and_opens_detail(user):
    d = make_run(get_state().results_dir, board="b1", outcome="failed",
                 junit='<testsuite><testcase classname="m" name="t_bad"><failure message="x"/></testcase></testsuite>')
    await user.open("/results")
    await user.should_see("b1")
    await user.should_see("failed")
    await user.open(f"/results/{d.name}")
    await user.should_see("t_bad")


async def test_empty_state(user):
    await user.open("/results")
    await user.should_see("No runs yet")


async def test_corrupt_run_is_skipped(user):
    make_run(get_state().results_dir, board="good")
    bad = get_state().results_dir / "bad"
    bad.mkdir()
    (bad / "run.json").write_text("{")
    await user.open("/results")
    await user.should_see("good")


async def test_unknown_run(user):
    await user.open("/results/nope")
    await user.should_see("Run not found")


async def test_traversal_run_id_is_not_found(user):
    await user.open("/results/%2e%2e")
    await user.should_see("Run not found")


async def test_detail_shows_logs_and_report(user):
    d = make_run(get_state().results_dir, board="b3", selected=["t.py::t_one"],
                 extra_args=["-k", "foo"])
    (d / "stdout.log").write_text("hello-from-stdout\n")
    (d / "report.html").write_text("<html></html>")
    (d / "console-logs").mkdir()
    (d / "console-logs" / "dut.log").write_text("console-content")
    await user.open(f"/results/{d.name}")
    await user.should_see("t.py::t_one")
    await user.should_see("Open HTML report")
    await user.should_see("dut.log")
    user.find("dut.log").click()
    await user.should_see("console-content")


async def test_no_report_link_without_file(user):
    d = make_run(get_state().results_dir, board="b4")
    await user.open(f"/results/{d.name}")
    await user.should_see("b4")
    await user.should_not_see("Open HTML report")


async def test_delete_run(user):
    d = make_run(get_state().results_dir, board="b2")
    await user.open(f"/results/{d.name}")
    user.find("Delete run").click()
    user.find("Confirm delete").click()
    for _ in range(100):  # the delete runs off the event loop
        if not d.exists():
            break
        await asyncio.sleep(0.05)
    assert not d.exists()
    await user.should_see("No runs yet")


async def test_delete_failure_notifies(user, monkeypatch):
    from boardfarm_ui.pages import results  # noqa: PLC0415

    def boom(*_a):
        raise OSError("busy")

    monkeypatch.setattr(results, "delete_run", boom)
    d = make_run(get_state().results_dir, board="b5")
    await user.open(f"/results/{d.name}")
    user.find("Delete run").click()
    user.find("Confirm delete").click()
    await user.should_see("Could not delete run: busy")
    assert d.exists()


async def test_markup_is_shown_literally(user):
    d = make_run(get_state().results_dir, board="<b>&\"x\"</b>",
                 junit='<testsuite><testcase classname="m" name="t"><failure message="&lt;i&gt;boom&lt;/i&gt;"/></testcase></testsuite>')
    await user.open(f"/results/{d.name}")
    await user.should_see("<b>&\"x\"</b>")
    await user.should_see("<i>boom</i>")


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
async def test_delete_failure_notifies_without_patching(user):
    d = make_run(get_state().results_dir, board="b6")
    (d / "sub").mkdir()
    (d / "sub" / "f").write_text("x")
    os.chmod(d / "sub", 0o500)
    try:
        await user.open(f"/results/{d.name}")
        user.find("Delete run").click()
        user.find("Confirm delete").click()
        await user.should_see("Could not delete run", retries=100)
        assert d.exists()
    finally:
        os.chmod(d / "sub", 0o700)


async def test_unfinished_run_is_shown_interrupted(user):
    d = make_run(get_state().results_dir, board="b7", outcome=None)
    await user.open("/results")
    await user.should_see("interrupted")
    await user.should_not_see("running")
    await user.open(f"/results/{d.name}")
    await user.should_see("interrupted")
    await user.open("/")
    await user.should_see("interrupted · b7")


async def test_active_run_is_running_and_cannot_be_deleted(user, tmp_path):
    from boardfarm_ui.run_executor import TestRunExecutor  # noqa: PLC0415
    from tests.fakes import FakeRunner, req  # noqa: PLC0415

    st = get_state()
    st.runners["fake"] = FakeRunner("import time; time.sleep(60)")
    st.executor = TestRunExecutor(st.results_dir, st.runners)
    run = await st.executor.start(req(tmp_path))
    try:
        await user.open("/results")
        await user.should_see("running")
        await user.open(f"/results/{run.run_dir.name}")
        await user.should_see("running")
        user.find("Delete run").click()
        await user.should_see("Stop the run first")
        await asyncio.sleep(0.2)
        assert run.run_dir.exists()
    finally:
        await st.executor.stop(grace=1)
