"""Lint and test boardfarm on multiple python environments."""

import os

import nox

_PYTHON_VERSIONS = ["3.11"]

# Fail nox session when run a program which
# is not installed in its virtualenv
nox.options.error_on_external_run = True


_PYTEST_LOGGER = "--log-level=ERROR" if os.getenv("JENKINS_AGENT_HOME") else ""


@nox.session(python=_PYTHON_VERSIONS)
def lint(session: nox.Session) -> None:
    """Lint boardfarm.

    # noqa: DAR101
    """
    session.install("--upgrade", ".[dev,api]")
    session.run("ruff", "format", "--check", ".")
    session.run("ruff", "check", ".")
    session.run("flake8", ".")
    session.run("mypy", "boardfarm3", "boardfarm3_control")


@nox.session(python=_PYTHON_VERSIONS)
def pylint(session: nox.Session) -> None:
    """Lint boardfarm using pylint without dev dependencies.

    # noqa: DAR101
    """
    session.install("--upgrade", ".[api]", "pylint", "pylint-per-file-ignores")
    session.run("pylint", "boardfarm3")


@nox.session(python=_PYTHON_VERSIONS)
def test(session: nox.Session) -> None:
    """Test boardfarm.

    # noqa: DAR101
    """
    # ./control brings docker and respx: without them unittests/control
    # cannot even be collected.
    session.install("--upgrade", ".[test,api]", "./control[dev]")
    if _PYTEST_LOGGER:
        session.run("pytest", _PYTEST_LOGGER, "unittests")
    else:
        session.run("pytest", "unittests")


@nox.session(python=_PYTHON_VERSIONS)
def integration(session: nox.Session) -> None:
    """Run control-plane integration tests against live agent subprocesses.

    # noqa: DAR101
    """
    session.install("--upgrade", ".[test,api]", "./control")
    if _PYTEST_LOGGER:
        session.run("pytest", _PYTEST_LOGGER, "integrationtests", "-v")
    else:
        session.run("pytest", "integrationtests", "-v")


@nox.session(python=_PYTHON_VERSIONS)
def boardfarm_help(session: nox.Session) -> None:
    """Execute boardfarm --help.

    This helps identifying integration issues with the plugins/devices.

    # noqa: DAR101
    """
    session.install("--upgrade", "-e", ".")
    session.run("boardfarm", "--help")


# Not in a plain ``nox`` run (CI's): it starts privileged docker:dind hosts.
# Run it with ``nox -s integration_multihost``.
@nox.session(python=_PYTHON_VERSIONS, default=False)
def integration_multihost(session: nox.Session) -> None:
    """Run the multi-host control-plane tests against two docker:dind lab hosts.

    Needs a local Docker daemon that can run privileged containers.

    # noqa: DAR101
    """
    session.install("--upgrade", ".[test,api]", "./control")
    if _PYTEST_LOGGER:
        session.run(
            "pytest",
            _PYTEST_LOGGER,
            "integrationtests/multihost",
            "-v",
            env={"BOARDFARM_IT_DIND": "1"},
        )
    else:
        session.run(
            "pytest",
            "integrationtests/multihost",
            "-v",
            env={"BOARDFARM_IT_DIND": "1"},
        )
