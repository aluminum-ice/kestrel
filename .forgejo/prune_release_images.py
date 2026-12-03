#!/usr/bin/env python3
"""Delete the disk images attached to releases older than a new stable release
(the Prune Release Images workflow). See docs/developer/releasing.md.

Usage: prune_release_images.py VERSION [--keep-stable N] [--dry-run]

VERSION is the stable release just published (X.Y.Z). Every published release
below it loses its image files (``*.7z`` and ``*.7z.sha256``), except the
newest KEEP_STABLE stable releases up to and including VERSION (default 1:
only VERSION itself). Releases newer than VERSION (the next cycle's betas) and
drafts are never touched.

Only the image files go. The releases, their notes and tags, and their
``update-manifest.json`` all stay: the Release workflow reads the release list
to pick the previous release, and the updates plugin reads every manifest
between a device's version and the latest to check the in-place update path.
In-place updates clone the release tag, so they never need the image.

The release list comes from the Forgejo API named by $RELEASES_API, read and
written with $TOKEN. Exits non-zero if VERSION isn't a published stable release
with its image attached (so the only copy of an image is never pruned), or if
any delete fails.
"""

import argparse
import os
import re
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from update_manifest import fetch_releases, key  # noqa: E402  (the sibling script)

IMAGE = re.compile(r".+\.7z(\.sha256)?")


def _published(releases):
    """(key, tag, release) for every published release with a version tag."""
    out = []
    for rel in releases:
        if not isinstance(rel, dict) or rel.get("draft"):
            continue
        k = key(rel.get("tag_name"))
        if k is not None:
            out.append((k, rel["tag_name"], rel))
    return out


def _images(rel):
    return [a for a in rel.get("assets") or [] if IMAGE.fullmatch(a.get("name") or "")]


def plan(releases, version, keep_stable=1):
    """The image assets to delete, as (release id, tag, asset id, name, size),
    oldest release first. Raises ValueError when pruning must not run."""
    here = key(version)
    if here is None or here[3] == 0:
        raise ValueError("%r is not a stable X.Y.Z release" % version)
    if keep_stable < 1:
        raise ValueError("keep_stable must be at least 1")
    published = _published(releases)
    current = [rel for k, _tag, rel in published if k == here]
    if not current or not any((a.get("name") or "").endswith(".7z")
                              for a in current[0].get("assets") or []):
        raise ValueError("release %s isn't published with its image attached; "
                         "not pruning older images" % version)
    stables = sorted((k for k, _tag, _rel in published if k[3] == 1 and k <= here),
                     reverse=True)
    keep = set(stables[:keep_stable])
    targets = []
    for k, tag, rel in sorted(published, key=lambda item: item[0]):
        if k >= here or k in keep:
            continue
        for asset in _images(rel):
            targets.append((rel["id"], tag, asset["id"], asset["name"],
                            int(asset.get("size") or 0)))
    return targets


def delete(api, token, targets, opener=urllib.request.urlopen):
    """Delete each target asset; returns the number that failed."""
    failed = 0
    for rel_id, tag, asset_id, name, _size in targets:
        req = urllib.request.Request("%s/releases/%d/assets/%d" % (api, rel_id, asset_id),
                                     method="DELETE")
        if token:
            req.add_header("Authorization", "token " + token)
        try:
            with opener(req, timeout=60) as resp:
                status = resp.status
        except urllib.error.HTTPError as exc:
            status = exc.code
        except OSError as exc:
            status = str(exc)
        ok = status in (204, 404)       # 404: already gone (a re-run)
        failed += not ok
        print("%s %s: %s" % ("deleted" if ok else "FAILED to delete", name,
                             status if not ok else tag))
    return failed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("version")
    ap.add_argument("--keep-stable", type=int, default=1)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    api, token = os.environ.get("RELEASES_API", ""), os.environ.get("TOKEN", "")
    releases = fetch_releases(api, token)
    if not releases:
        sys.stderr.write("could not read the release list; nothing pruned\n")
        return 1
    try:
        targets = plan(releases, args.version, args.keep_stable)
    except ValueError as exc:
        sys.stderr.write("%s\n" % exc)
        return 1
    total = sum(t[4] for t in targets)
    print("%d image file(s), %.2f GB, below %s (keeping the newest %d stable)"
          % (len(targets), total / 1e9, args.version, args.keep_stable))
    if args.dry_run:
        for _rid, tag, _aid, name, size in targets:
            print("would delete %s (%s, %d MB)" % (name, tag, size >> 20))
        return 0
    return 1 if delete(api, token, targets) else 0


if __name__ == "__main__":
    sys.exit(main())
