#!/usr/bin/env python3
"""Upload local files from an interactive Kubernetes pod to the taxi HDFS.

Run INSIDE a pod with Python and network access to NameNode and DataNode.
Install dependency: python -m pip install hdfs

Check NameNode access (this does not test a DataNode upload):
    python /tmp/upload_hdfs.py --check

Expected staging folder: /tmp/data/reference, /tmp/data/taxi, /tmp/data/weather
Upload the reference folder first:
    python /tmp/upload_hdfs.py --source /tmp/data/reference --dest /raw/reference
Preview a weather upload without connecting or changing HDFS:
    python /tmp/upload_hdfs.py --source /tmp/data/weather --dest /raw/weather --dry-run
Upload weather files:
    python /tmp/upload_hdfs.py --source /tmp/data/weather --dest /raw/weather

Subfolders and original bytes are preserved. Existing target files cause an
error before uploads begin. No files are deleted or overwritten. A failed batch
can leave earlier successful uploads in HDFS; upload remaining files separately.
Files in /tmp are staging copies, not durable HDFS storage.
"""

import argparse
from pathlib import Path, PurePosixPath
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", default="/tmp/data")
    parser.add_argument("--dest", default="/raw")
    parser.add_argument("--url", default="http://taxi-platform-namenode:9870")
    parser.add_argument("--user", default="root")
    parser.add_argument("--check", action="store_true", help="List HDFS root only")
    parser.add_argument("--dry-run", action="store_true", help="Preview without connecting")
    args = parser.parse_args()

    uploads = []
    if not args.check:
        source = Path(args.source).resolve()
        dest = PurePosixPath(args.dest)
        if not source.is_dir():
            raise ValueError(f"Source folder not found inside this pod: {source}")
        if not dest.is_absolute() or ".." in dest.parts:
            raise ValueError("--dest must be an absolute HDFS path without '..'")
        for path in sorted(source.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"Symbolic links are not supported: {path}")
            if path.is_file():
                target = str(dest / path.relative_to(source).as_posix())
                uploads.append((path, target))
        if not uploads:
            raise ValueError(f"No files found in {source}")
        for path, target in uploads:
            print(f"{path} -> {target} ({path.stat().st_size:,} bytes)")
        total = sum(path.stat().st_size for path, _ in uploads)
        print(f"Total: {len(uploads)} files, {total / 1024**2:.2f} MiB", flush=True)
        if args.dry_run:
            print("Preview only. No connection or upload was made.")
            return

    try:
        from hdfs import InsecureClient
    except ImportError:
        raise RuntimeError("Install the dependency: python -m pip install hdfs") from None

    client = InsecureClient(args.url, user=args.user, timeout=120)
    print(f"Connecting to {args.url}", flush=True)
    if args.check:
        print("HDFS root:", client.list("/"))
        return

    # Check every destination before writing to avoid accidental replacements.
    for _, target in uploads:
        if client.status(target, strict=False) is not None:
            raise FileExistsError(f"Target already exists; nothing uploaded: {target}")

    for path, target in uploads:
        client.makedirs(str(PurePosixPath(target).parent))
        print(f"Uploading {target}", flush=True)
        client.upload(target, str(path), overwrite=False)
        if client.status(target)["length"] != path.stat().st_size:
            raise RuntimeError(f"Uploaded size does not match source: {target}")
        print(f"OK: {target} (size verified)", flush=True)
    print("Upload complete. The original local files are preserved.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr)
        sys.exit(1)