#!/usr/bin/env python3
"""Download monthly TLC Yellow Taxi Parquet files directly into HDFS.

Run INSIDE taxi-import. Dependencies: requests and hdfs (already used there).
Preview a period:
  python /tmp/download_taxi_hdfs.py --start 2009-01 --end 2024-12 --plan
Download that period:
  python /tmp/download_taxi_hdfs.py --start 2009-01 --end 2024-12

Uses TLC's direct public monthly file URLs; no HTML catalog request is needed.
The default period is January 2009 through December 2024 inclusive. Override
--start/--end to select a smaller period. Network errors and HTTP 403/429/5xx
are retried up to five times. Files still failing are reported at the end with
an INCOMPLETE result and exit code 1; other months can still finish. Run the
same command again to retry missing months without replacing finished files.

One month is streamed at a time without storing the complete file in pod memory
or on its local disk. Existing files are skipped only if their size matches the
source; mismatched files cause an error and are never overwritten. Failed
uploads are removed under their unique temporary names. Completed files remain.
The files contain all NYC zones; Spark must later filter Manhattan pickups.
"""

import argparse
from datetime import datetime
from pathlib import PurePosixPath
import shutil
import subprocess
import sys
import time
from uuid import uuid4

BASE_URL = "https://d37ci6vzurychx.cloudfront.net/trip-data"
GIB = 1024 ** 3


class TransferError(RuntimeError):
    """A streamed transfer did not produce the expected complete file."""


def retry_network(action, label, attempts):
    """Retry a whole attempt, including cleanup of a partial streamed file."""
    import requests
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except (requests.exceptions.RequestException, TransferError) as error:
            response = getattr(error, "response", None)
            status = getattr(response, "status_code", None)
            retryable = status is None or status in (403, 408, 429) or status >= 500
            if not retryable or attempt == attempts:
                raise
            delay = min(2 ** attempt, 30)
            print(f"RETRY {label}: attempt {attempt}/{attempts} failed: {error}. "
                  f"Trying again in {delay}s.", flush=True)
            time.sleep(delay)


def report_failures(failures):
    if not failures:
        return 0
    print(f"INCOMPLETE: {len(failures)} month(s) failed. Completed files are preserved.",
          file=sys.stderr)
    for month, stage, error in failures:
        print(f"FAILED {month} ({stage}): {error}", file=sys.stderr)
    print("Run the same command again to retry missing months. Do not delete completed files.",
          file=sys.stderr)
    return 1


def remote_size(session, url):
    """Get size without downloading the file, with a ranged-GET fallback."""
    with session.head(url, allow_redirects=True, timeout=(30, 60)) as response:
        if response.status_code == 200:
            size = int(response.headers.get("Content-Length", "0"))
            if size > 0:
                return size
        elif response.status_code not in (403, 405, 501):
            response.raise_for_status()
    # Some public file hosts do not support HEAD. Fetch at most one response
    # byte; if Range is ignored, close the response without reading its body.
    with session.get(url, headers={"Range": "bytes=0-0"}, stream=True,
                     timeout=(30, 60)) as response:
        response.raise_for_status()
        if response.status_code == 206:
            size = int(response.headers.get("Content-Range", "0/0").rsplit("/", 1)[-1])
        elif response.status_code == 200:
            size = int(response.headers.get("Content-Length", "0"))
        else:
            raise RuntimeError(f"Unexpected file metadata response: {response.status_code}")
        if size <= 0:
            raise RuntimeError(f"Cannot determine source size: {url}")
        return size


def months(start, end):
    first = datetime.strptime(start, "%Y-%m")
    last = datetime.strptime(end, "%Y-%m")
    if first > last:
        raise ValueError("--start must be before or equal to --end")
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        yield f"{year:04d}-{month:02d}"
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def available_bytes(uri):
    executable = shutil.which("hdfs")
    if not executable:
        raise RuntimeError("Hadoop CLI 'hdfs' is missing; run inside the course interactive pod")
    result = subprocess.run([executable, "dfs", "-fs", uri, "-df", "/"],
                            check=True, capture_output=True, text=True)
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 5 and fields[0].startswith("hdfs://"):
            return int(fields[3])
    raise RuntimeError("Could not read HDFS free space from: " + result.stdout)


def stream_month(session, client, url, target, expected_size):
    # A hidden, unique temporary path keeps incomplete files out of Spark reads.
    parent = str(PurePosixPath(target).parent)
    temporary = f"{parent}/.{PurePosixPath(target).name}.{uuid4().hex}.uploading"
    client.makedirs(parent)
    try:
        with session.get(url, stream=True, timeout=(30, 120)) as response:
            response.raise_for_status()
            count, first, tail = 0, b"", b""
            with client.write(temporary, overwrite=False) as writer:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if not chunk:
                        continue
                    first = (first + chunk)[:4]
                    tail = (tail + chunk)[-4:]
                    writer.write(chunk)
                    count += len(chunk)
            if count != expected_size:
                raise TransferError(f"Download size mismatch: {count} != {expected_size}")
            if first != b"PAR1" or tail != b"PAR1":
                raise TransferError("The downloaded file does not have standard Parquet markers")
            if client.status(temporary)["length"] != count:
                raise TransferError("HDFS file size does not match downloaded size")
        # Refuse to rename onto a file created by someone else during upload.
        if client.status(target, strict=False) is not None:
            raise FileExistsError(f"Target appeared during upload: {target}")
        client.rename(temporary, target)
        if client.status(target)["length"] != expected_size:
            raise RuntimeError("Final HDFS file size mismatch")
    finally:
        try:
            client.delete(temporary)
        except Exception as error:
            print(f"Could not remove temporary upload {temporary}: {error}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", default="2009-01", help="First month (default: 2009-01)")
    parser.add_argument("--end", default="2024-12", help="Last month inclusive (default: 2024-12)")
    parser.add_argument("--plan", action="store_true", help="Check sizes and space; do not upload")
    parser.add_argument("--dest", default="/raw/taxi")
    parser.add_argument("--url", default="http://taxi-platform-namenode:9870")
    parser.add_argument("--hdfs-uri", default="hdfs://taxi-platform-namenode:8020")
    parser.add_argument("--attempts", type=int, default=5, help="Attempts per file (default: 5)")
    args = parser.parse_args()
    if not 1 <= args.attempts <= 10:
        raise ValueError("--attempts must be between 1 and 10")
    periods = list(months(args.start, args.end))
    dest = PurePosixPath(args.dest)
    if not dest.is_absolute() or ".." in dest.parts:
        raise ValueError("--dest must be an absolute HDFS path without '..'")

    import requests
    from hdfs import InsecureClient
    client = InsecureClient(args.url, user="root", timeout=120)
    pending = []
    failures = []
    with requests.Session() as session:
        session.headers.update({"Accept-Encoding": "identity"})
        for period in periods:
            name = f"yellow_tripdata_{period}.parquet"
            url = f"{BASE_URL}/{name}"
            try:
                size = retry_network(lambda: remote_size(session, url), name, args.attempts)
            except requests.exceptions.RequestException as error:
                failures.append((period, "source metadata", str(error)))
                print(f"FAILED {period}: {error}. Checking the next month.", flush=True)
                continue
            target = str(dest / name)
            status = client.status(target, strict=False)
            if status is not None:
                if status["type"] != "FILE" or status["length"] != size:
                    raise FileExistsError(f"Existing target differs; not overwritten: {target}")
                print(f"SKIP {name}: already exists with matching size", flush=True)
            else:
                pending.append((url, target, size))
                print(f"PLAN {name}: {size / 1024**2:.1f} MiB", flush=True)
        total = sum(size for _, _, size in pending)
        if not pending:
            if failures:
                return report_failures(failures)
            print("All requested files already exist with matching sizes.")
            return
        free = available_bytes(args.hdfs_uri)
        # This calculation matches the taxi chart's replication factor of one.
        # Reserve 10 percent of free space (at least 128 MiB) for other activity.
        reserve = max(128 * 1024**2, int(free * 0.10))
        print(f"New files: {len(pending)}; download: {total / GIB:.2f} GiB; "
              f"HDFS free: {free / GIB:.2f} GiB", flush=True)
        fits = total + reserve <= free
        if args.plan:
            print("PLAN ONLY. No files were downloaded or uploaded.")
            if failures:
                print("PARTIAL PLAN: the size above excludes months whose source check failed.")
                return report_failures(failures)
            print("Period fits with space reserved." if fits else
                  "NOT ENOUGH SPACE. Choose fewer months or increase HDFS storage.")
            return
        if not fits:
            raise RuntimeError("Not enough HDFS space for this period plus a reserve")
        for index, (url, target, size) in enumerate(pending, 1):
            free = available_bytes(args.hdfs_uri)
            if size + 128 * 1024**2 > free:
                raise RuntimeError("HDFS free space changed; stopping before the next file")
            print(f"[{index}/{len(pending)}] Uploading {target}", flush=True)
            try:
                retry_network(lambda: stream_month(session, client, url, target, size),
                              PurePosixPath(target).name, args.attempts)
            except (requests.exceptions.RequestException, TransferError) as error:
                failures.append((PurePosixPath(target).name, "download/upload", str(error)))
                print(f"FAILED {target}: {error}. Continuing with the next month.", flush=True)
                continue
            print(f"OK {target}", flush=True)
    if failures:
        return report_failures(failures)
    print("Finished. Files remain in their original Parquet format.")


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr)
        sys.exit(1)