"""ci/validate.Dockerfile contract: the validate CI image with PostgreSQL 16 preinstalled.

It is the verdify-platform-ci job image (verdify-ci-validate): python:3.13-bookworm with its Debian packages
upgraded, plus the PGDG PostgreSQL 16 toolchain. With the toolchain installed, ``postgres_bin()`` in scripts/qualify-component-containment.py no longer
downloads it on every run. Kaniko reads ci/validate.Dockerfile.dockerignore in place of the root .dockerignore,
so the ignore file must admit exactly the Dockerfile's COPY inputs.
"""

from __future__ import annotations

import hashlib
import importlib.util
import inspect
import re
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = REPO_ROOT / "ci/validate.Dockerfile"
DOCKERIGNORE = REPO_ROOT / "ci/validate.Dockerfile.dockerignore"
# python:3.13-bookworm from the estate registry (the jvallery/estate-ci mirrors.txt copy of the index the
# verdify-platform-ci set ran before this image became its job image). Bump it together with that mirror.
BASE_IMAGE = (
    "registry.vallery.net/jvallery/estate-ci/mirror/docker.io/library/python"
    "@sha256:cc55e4ded9c95f6ce2133b3d096db43f214d280c2a8af65d83e246c8fa7d168c"
)
PGDG_KEY = "db/qualification/pgdg-ACCC4CF8.asc"
KEYRING = "/etc/apt/keyrings/pgdg-ACCC4CF8.asc"
PGCRYPTO = "/usr/share/postgresql/16/extension/pgcrypto.control"


def _text() -> str:
    return DOCKERFILE.read_text(encoding="utf-8")


def _stages(text: str) -> list[dict]:
    """Stages in order: base image, stage name and instructions, continuation lines joined, comments dropped."""
    stages: list[dict] = []
    for raw in text.replace("\\\n", " ").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        keyword, _, rest = line.partition(" ")
        if keyword.upper() == "FROM":
            words = rest.split()
            name = words[2] if len(words) == 3 and words[1].upper() == "AS" else None
            stages.append({"base": words[0], "name": name, "lines": []})
        else:
            assert stages, f"instruction before FROM: {line}"
            stages[-1]["lines"].append(line)
    return stages


def _keyword(line: str) -> str:
    return line.split(None, 1)[0].upper()


def _final_run(marker: str) -> str:
    runs = [line for line in _stages(_text())[-1]["lines"] if _keyword(line) == "RUN" and marker in line]
    assert len(runs) == 1, runs
    return runs[0]


def _qualifier():
    spec = importlib.util.spec_from_file_location(
        "qualify_component_containment", REPO_ROOT / "scripts/qualify-component-containment.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _kaniko_excludes(path: str, rules: list[str]) -> bool:
    """moby/patternmatcher v0.6.0 ``Matches``, which Kaniko v1.23.2 applies to each build-context path.

    Rules apply in order. A rule is tried against the path and then against the path's leading directories cut to
    the rule's depth. Only literal and ``*`` rules are modelled; the caller asserts the file uses no others.
    """
    matched = False
    parents = PurePosixPath(path).parent.parts
    for rule in rules:
        exclusion = rule.startswith("!")
        if exclusion != matched:
            continue
        pattern = rule.removeprefix("!")
        regex = "[^/]*".join(re.escape(part) for part in pattern.split("*"))
        depth = len(pattern.split("/"))
        hit = re.fullmatch(regex, path) is not None
        if not hit and parents and depth <= len(parents):
            hit = re.fullmatch(regex, "/".join(parents[:depth])) is not None
        if hit:
            matched = not exclusion
    return matched


def test_every_from_is_the_estate_registry_python_mirror():
    stages = _stages(_text())
    assert [(stage["base"], stage["name"]) for stage in stages] == [
        (BASE_IMAGE, "source-metadata"),
        (BASE_IMAGE, None),
    ]


def test_base_packages_are_upgraded_and_security_floors_checked_after_install():
    # The upgrade carries the bookworm-security fixes the upstream index lacks, so the image passes the CVE gate.
    install = _final_run("postgresql-16")
    order = [
        "RUN set -eux;",
        "apt-get update",
        "apt-get -y upgrade",
        "apt-get install -y --no-install-recommends postgresql-common",
        "postgresql-16 postgresql-client-16",
        """dpkg --compare-versions "$(dpkg-query -W -f='${Version}' linux-libc-dev)" ge 6.1.195-1;""",
        """dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libfdisk1)" ge 2.38.1-5+deb12u4;""",
        """dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libexpat1)" ge 2.5.0-1+deb12u6;""",
        """dpkg --compare-versions "$(dpkg-query -W -f='${Version}' passwd)" ge 1:4.13.1+dfsg1-0+deb12u1;""",
        "rm -rf /var/lib/apt/lists/*",
    ]
    assert [install.index(step) for step in order] == sorted(install.index(step) for step in order)


def test_no_forbidden_instructions():
    seen: list[str] = []
    for stage in _stages(_text()):
        for line in stage["lines"]:
            # ADD, a COPY flag other than --from=<earlier stage> (--chown, --chmod, --link) or a $ or backslash in a
            # COPY line makes the in-cluster Kaniko path rebuild every image.
            assert _keyword(line) != "ADD", line
            if _keyword(line) == "COPY":
                flags = [word for word in line.split()[1:] if word.startswith("--")]
                assert flags == [] or (len(flags) == 1 and flags[0].removeprefix("--from=") in seen), line
                assert "$" not in line and "\\" not in line, line
        if stage["name"]:
            seen.append(stage["name"])
    # The validate step runs `bash -euc` as root in the base's environment, so the final stage only adds files: no
    # ENV, USER, WORKDIR, ENTRYPOINT, CMD or anything else that changes how its script runs.
    assert {_keyword(line) for line in _stages(_text())[-1]["lines"]} <= {"COPY", "RUN", "LABEL"}


def test_pgdg_key_is_the_vendored_copy_checked_against_the_pinned_hash_before_apt_uses_it():
    qualifier = _qualifier()
    assert qualifier.PGDG_KEY_FILE == REPO_ROOT / PGDG_KEY
    assert hashlib.sha256(qualifier.PGDG_KEY_FILE.read_bytes()).hexdigest() == qualifier.PGDG_KEY_SHA256
    assert f"COPY {PGDG_KEY} {KEYRING}" in _stages(_text())[-1]["lines"]
    install = _final_run("postgresql-16")
    check = f"echo '{qualifier.PGDG_KEY_SHA256}  {KEYRING}' | sha256sum -c -"
    # signed-by trusts the key for the PGDG source only. The suite is the base's Debian release, asserted first.
    source = f"echo 'deb [signed-by={KEYRING}] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main'"
    release = "grep -qx 'VERSION_CODENAME=bookworm' /etc/os-release"
    assert max(install.index(check), install.index(release), install.index(source)) < install.index("apt-get update")


def test_postgresql_16_is_installed_at_the_paths_postgres_bin_checks():
    qualifier = _qualifier()
    installed = inspect.signature(qualifier.postgres_bin).parameters["installed"].default
    assert installed == Path("/usr/lib/postgresql/16/bin")
    assert f'Path("{PGCRYPTO}").is_file()' in inspect.getsource(qualifier.postgres_bin)
    install = _final_run("postgresql-16")
    assert "apt-get install -y --no-install-recommends postgresql-16 postgresql-client-16" in install
    # The build fails instead of shipping an image that would still take the runtime fetch.
    assert f"test -x {installed}/initdb" in install
    assert f"test -f {PGCRYPTO}" in install


def test_packages_only_no_cluster_or_server_and_apt_lists_are_cleaned():
    install = _final_run("postgresql-16")
    order = [
        "apt-get install -y --no-install-recommends postgresql-common",
        "sed -ri 's/#(create_main_cluster) .*$/\\1 = false/' /etc/postgresql-common/createcluster.conf",
        "grep -qx 'create_main_cluster = false' /etc/postgresql-common/createcluster.conf",
        "postgresql-16 postgresql-client-16",
        "rm -rf /var/lib/apt/lists/*",
    ]
    assert [install.index(step) for step in order] == sorted(install.index(step) for step in order)
    assert install.endswith('test -z "$(pg_lsclusters --no-header)"')
    assert not re.search(r"\b(pg_createcluster|pg_ctlcluster|pg_ctl|systemctl|service postgresql)\b", _text())


def test_no_go_tool_binaries_are_baked():
    # kustomize comes from the runner image (ci_require_runner_tools); an upstream release binary here carried a
    # fixable Go standard-library CVE into the image and blocked the CVE gate.
    assert "kustomize" not in "\n".join(_stages(_text())[-1]["lines"])


def test_source_revision_is_baked_from_git_sha():
    metadata, final = (stage["lines"] for stage in _stages(_text()))
    text = " ".join(metadata)
    assert "ARG GIT_SHA=unknown" in metadata
    assert "COPY .git /tmp/verdify-git-metadata" in metadata
    assert "grep -Eq '^[0-9a-f]{40}$'" in text
    assert "> /out/source-revision" in text
    assert "chmod 0444 /out/source-revision" in text
    assert "COPY --from=source-metadata /out/source-revision /etc/verdify/source-revision" in final


def test_build_context_admits_only_the_copy_inputs():
    rules = [line.strip() for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines()]
    rules = [rule for rule in rules if rule and not rule.startswith("#")]
    assert all(re.fullmatch(r"!?[A-Za-z0-9._/*-]+", rule) and "**" not in rule for rule in rules), rules
    sources = [
        line.split()[1]
        for stage in _stages(_text())
        for line in stage["lines"]
        if _keyword(line) == "COPY" and not line.split()[1].startswith("--from=")
    ]
    assert sources == [".git", PGDG_KEY]
    # Kaniko skips a file inside an excluded directory, so every parent must be admitted as well.
    for path in (".git", ".git/HEAD", "db", "db/qualification", PGDG_KEY):
        assert not _kaniko_excludes(path, rules), path
    for path in (
        ".env",
        ".git/config",
        ".git/refs/heads/main",
        "api/main.py",
        "ci/validate.Dockerfile",
        "db/schema.sql",
        "db/qualification/268-planner-bootstrap-candidate.sql",
        "scripts/qualify-component-containment.py",
    ):
        assert _kaniko_excludes(path, rules), path


PIP_PIN = "pip==26.3 --hash=sha256:f3b60b20ffaadd4415ed7957212a38ac63fa4c5fa375bd0f4a797777940fad13"


def test_pip_is_upgraded_from_one_hash_pinned_wheel_after_the_packages():
    # pip's vendored msgpack and urllib3 carried fixable High findings until pip 26.3 (#2005).
    upgrade = _final_run("pip-upgrade.txt")
    assert f"printf '%s\\n' '{PIP_PIN}' > /tmp/pip-upgrade.txt" in upgrade
    install = upgrade[upgrade.index("python3 -m pip install") :]
    for flag in ("--require-hashes", "--only-binary=:all:", "--no-cache-dir", "-r /tmp/pip-upgrade.txt"):
        assert flag in install.split(";")[0], flag
    assert "grep -q '^pip 26\\.3 '" in upgrade
    lines = _stages(_text())[-1]["lines"]
    assert lines.index(upgrade) > lines.index(_final_run("postgresql-16"))
