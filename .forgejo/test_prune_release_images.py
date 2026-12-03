"""Tests for the Prune Release Images workflow's script
(prune_release_images.py). Run by `make test`."""

import importlib.util
import io
import os
import urllib.error

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pr = _load("prune_release_images_under_test", "prune_release_images.py")

_ids = iter(range(1, 10_000))


def _rel(tag, image=True, **extra):
    """A release as the Forgejo API lists it, with the Release workflow's files."""
    assets = [{"id": next(_ids), "name": "update-manifest.json", "size": 200}]
    if image:
        assets += [{"id": next(_ids), "name": "kestrel-%s.7z" % tag, "size": 600 << 20},
                   {"id": next(_ids), "name": "kestrel-%s.7z.sha256" % tag, "size": 90}]
    return dict({"id": next(_ids), "tag_name": tag, "prerelease": "-beta." in tag,
                 "draft": False, "assets": assets}, **extra)


RELEASES = [_rel("1.0.9"), _rel("1.0.10-beta.1"), _rel("1.0.10"),
            _rel("1.0.11-beta.1"), _rel("1.0.11-beta.2"), _rel("1.0.11"),
            _rel("1.0.12-beta.1")]


def _pruned(targets):
    return sorted({(tag, name) for _r, tag, _a, name, _s in targets})


def test_prunes_every_older_image_and_keeps_the_new_one():
    targets = pr.plan(RELEASES, "1.0.11")
    tags = {tag for _r, tag, _a, _n, _s in targets}
    assert tags == {"1.0.9", "1.0.10-beta.1", "1.0.10", "1.0.11-beta.1", "1.0.11-beta.2"}
    assert ("1.0.10", "kestrel-1.0.10.7z.sha256") in _pruned(targets)


def test_never_deletes_a_manifest():
    names = {name for _r, _t, _a, name, _s in pr.plan(RELEASES, "1.0.11")}
    assert names and all(n.endswith((".7z", ".7z.sha256")) for n in names)


def test_releases_newer_than_the_stable_are_left_alone():
    tags = {tag for _r, tag, _a, _n, _s in pr.plan(RELEASES, "1.0.11")}
    assert "1.0.12-beta.1" not in tags and "1.0.11" not in tags


def test_keep_stable_keeps_the_previous_stable_images():
    tags = {tag for _r, tag, _a, _n, _s in pr.plan(RELEASES, "1.0.11", keep_stable=2)}
    assert "1.0.10" not in tags
    assert {"1.0.9", "1.0.10-beta.1", "1.0.11-beta.1"} <= tags


def test_drafts_and_unversioned_tags_are_left_alone():
    releases = RELEASES + [_rel("1.0.8", draft=True), _rel("nightly")]
    tags = {tag for _r, tag, _a, _n, _s in pr.plan(releases, "1.0.11")}
    assert "1.0.8" not in tags and "nightly" not in tags


def test_releases_already_pruned_are_skipped():
    releases = [_rel("1.0.9", image=False), _rel("1.0.10")]
    assert pr.plan(releases, "1.0.10") == []


@pytest.mark.parametrize("version", ["1.0.12-beta.1", "v1.0.11", "latest"])
def test_refuses_anything_but_a_stable_version(version):
    with pytest.raises(ValueError):
        pr.plan(RELEASES, version)


def test_refuses_when_the_new_release_has_no_image():
    # Never prune older images while the new release lacks its own: they could
    # be the only images left.
    with pytest.raises(ValueError):
        pr.plan(RELEASES + [_rel("1.0.13", image=False)], "1.0.13")
    with pytest.raises(ValueError):
        pr.plan(RELEASES, "1.0.13")                     # not published at all
    with pytest.raises(ValueError):
        pr.plan(RELEASES + [_rel("1.0.13", draft=True)], "1.0.13")
    only_sum = _rel("1.0.13")                           # the .sha256 but no .7z
    only_sum["assets"] = [a for a in only_sum["assets"] if not a["name"].endswith(".7z")]
    with pytest.raises(ValueError):
        pr.plan(RELEASES + [only_sum], "1.0.13")


def test_refuses_keep_stable_below_one():
    with pytest.raises(ValueError):
        pr.plan(RELEASES, "1.0.11", keep_stable=0)


class _Resp:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_delete_calls_the_asset_endpoint_and_counts_failures():
    calls = []

    def opener(req, timeout):
        calls.append((req.get_method(), req.full_url, req.get_header("Authorization")))
        if req.full_url.endswith("/assets/3"):
            raise urllib.error.HTTPError(req.full_url, 403, "forbidden", {}, io.BytesIO())
        if req.full_url.endswith("/assets/4"):
            raise urllib.error.HTTPError(req.full_url, 404, "gone", {}, io.BytesIO())
        return _Resp(204)

    targets = [(10, "1.0.9", 2, "kestrel-1.0.9.7z", 1), (10, "1.0.9", 3, "a.7z.sha256", 1),
               (11, "1.0.10", 4, "kestrel-1.0.10.7z", 1)]
    failed = pr.delete("https://forge.example/api/v1/repos/o/r", "t0k", targets, opener)
    assert failed == 1                                   # the 404 is a re-run, not a failure
    assert calls[0] == ("DELETE", "https://forge.example/api/v1/repos/o/r/releases/10/assets/2",
                        "token t0k")


def test_main_dry_run_deletes_nothing(monkeypatch, capsys):
    monkeypatch.setattr(pr, "fetch_releases", lambda api, token: RELEASES)
    monkeypatch.setattr(pr, "delete", lambda *a, **k: pytest.fail("deleted on a dry run"))
    assert pr.main(["1.0.11", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would delete kestrel-1.0.9.7z" in out and "kestrel-1.0.11.7z" not in out


def test_main_fails_when_the_list_cant_be_read(monkeypatch):
    monkeypatch.setattr(pr, "fetch_releases", lambda api, token: [])
    assert pr.main(["1.0.11"]) == 1
