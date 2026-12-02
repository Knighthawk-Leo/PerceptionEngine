from __future__ import annotations

import argparse
import json
import logging

from videorag.logs import setup_logging

log = logging.getLogger("videorag")


def cmd_setup(_: argparse.Namespace) -> None:
    from videorag import db
    applied = db.migrate()
    n = db.sync_cameras()
    print(f"migrations applied: {applied or 'none (up to date)'}; cameras synced: {n}")


def cmd_record(a: argparse.Namespace) -> None:
    from videorag import recorder
    recorder.run(a.camera or None)


def cmd_work(a: argparse.Namespace) -> None:
    from videorag.pipeline import worker
    worker.run(stages=a.stage or None, threads=a.threads)


def cmd_serve(a: argparse.Namespace) -> None:
    import uvicorn
    from videorag.config import settings
    s = settings()
    uvicorn.run("videorag.api.app:app", host=a.host or s.api_host, port=a.port or s.api_port, log_level="info")


def cmd_status(_: argparse.Namespace) -> None:
    from videorag import db
    out = {
        "cameras": db.fetch_all(
            """SELECT c.id, count(k.id) AS chunks, round(coalesce(sum(k.duration_s), 0)::numeric / 60, 1) AS minutes,
                      max(k.ended_at) AS last_chunk
               FROM cameras c LEFT JOIN chunks k ON k.camera_id = c.id GROUP BY c.id ORDER BY c.id"""),
        "jobs": db.fetch_all("SELECT stage, status, count(*) AS n FROM jobs GROUP BY 1, 2 ORDER BY 1, 2"),
    }
    print(json.dumps(out, indent=2, default=str))


def cmd_ingest(_: argparse.Namespace) -> None:
    """Register chunks whose sidecar JSON exists but which never reached the database."""
    from videorag import db
    from videorag.config import settings
    from videorag.recorder.camera import insert_chunk
    s = settings()
    known = {r["path"] for r in db.fetch_all("SELECT path FROM chunks")}
    added = 0
    previous: dict[str, int] = {}   # camera -> last registered chunk, to restore continuation links
    with db.connect() as c:
        metas = [json.loads(p.read_text()) for p in s.recordings_dir.glob("*/*/*.json")]
        for meta in sorted(metas, key=lambda m: (m["camera_id"], m["started_at"])):
            if meta["path"] in known or not s.abs(meta["path"]).exists():
                previous.pop(meta["camera_id"], None)
                continue
            session = c.execute(
                "SELECT id FROM stream_sessions WHERE camera_id = %s AND started_at <= %s "
                "AND (ended_at IS NULL OR ended_at >= %s) ORDER BY started_at DESC LIMIT 1",
                (meta["camera_id"], meta["started_at"], meta["started_at"])).fetchone()
            cont = previous.get(meta["camera_id"]) if meta.get("continues_previous") else None
            previous[meta["camera_id"]] = insert_chunk(c, meta, session["id"] if session else None, cont)
            added += 1
    print(f"registered {added} chunk(s)")


def cmd_reset_stage(a: argparse.Namespace) -> None:
    """Re-run a stage for all chunks (e.g. after swapping a model)."""
    from videorag import db
    with db.conn() as c:
        n = c.execute("UPDATE jobs SET status = 'pending', attempts = 0, run_after = now(), last_error = NULL "
                      "WHERE stage = %s", (a.stage,)).rowcount
    print(f"reset {n} {a.stage} job(s)")


def cmd_rescan_events(a: argparse.Namespace) -> None:
    """Replay stored clips through the motion detector to fill camera-view events for footage recorded before the
    detector reported them. Clips are replayed in order per camera so the detector has its usual history."""
    import av
    from videorag import db
    from videorag.config import load_cameras, settings
    from videorag.recorder.chunker import Chunker
    from videorag.recorder.motion import MotionDetector
    s = settings()
    for cam in load_cameras():
        if a.camera and cam.id not in a.camera:
            continue
        rows = db.fetch_all("SELECT id, path, events FROM chunks WHERE camera_id = %s AND id >= %s ORDER BY id",
                            (cam.id, a.since_id))
        det, changed = None, 0
        for r in rows:
            try:
                c = av.open(str(s.abs(r["path"])))
            except Exception as e:
                print(f"  skip {r['id']}: {e}")
                continue
            vs = c.streams.video[0]
            if det is None:
                det = MotionDetector(cam.recorder, vs.codec_context.width, vs.codec_context.height)
            fps = float(vs.average_rate or 25)
            every = max(1, round(fps / cam.recorder.analysis_fps))
            ch = Chunker(cam.recorder, vs, vs.time_base, s.data_dir, lambda _: None)
            i = 0
            for fr in c.decode(vs):
                i += 1
                if i % every:
                    continue
                smp = det.update(fr.reformat(width=det.w, height=det.h, format="gray").to_ndarray())
                if smp.event:
                    ch.events.append((i / fps, smp.event, smp.detail or {}))
            c.close()
            spans = ch._event_spans(0.0, i / fps)
            if spans != (r["events"] or []):
                db.execute("UPDATE chunks SET events = %s WHERE id = %s", (db.Jsonb(spans), r["id"]))
                db.execute("""INSERT INTO jobs (chunk_id, stage) VALUES (%s, 'score') ON CONFLICT (chunk_id, stage)
                              DO UPDATE SET status = 'pending', attempts = 0, run_after = now()""", (r["id"],))
                changed += 1
                print(f"  {cam.id} clip {r['id']}: {[e['kind'] for e in spans]}")
        print(f"{cam.id}: {len(rows)} clips replayed, {changed} updated")


def cmd_profile(a: argparse.Namespace) -> None:
    from videorag import profile
    out = profile.build(a.camera)
    print(json.dumps(out, indent=2))


def main() -> None:
    setup_logging()
    ap = argparse.ArgumentParser(prog="videorag")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup", help="apply migrations and sync cameras.json into the database").set_defaults(fn=cmd_setup)
    p = sub.add_parser("record", help="run the motion recorder")
    p.add_argument("--camera", action="append", help="camera id (repeatable); default all enabled")
    p.set_defaults(fn=cmd_record)
    p = sub.add_parser("work", help="run pipeline workers")
    p.add_argument("--stage", action="append", help="limit to stage(s)")
    p.add_argument("--threads", type=int, default=None)
    p.set_defaults(fn=cmd_work)
    p = sub.add_parser("serve", help="run the HTTP API and UI")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.set_defaults(fn=cmd_serve)
    sub.add_parser("status", help="chunk and job counts").set_defaults(fn=cmd_status)
    sub.add_parser("ingest", help="register chunks from sidecar JSON files").set_defaults(fn=cmd_ingest)
    p = sub.add_parser("reset-stage", help="mark every job of a stage pending again")
    p.add_argument("stage")
    p.set_defaults(fn=cmd_reset_stage)
    p = sub.add_parser("rescan-events", help="replay stored clips to fill camera-view (tamper) events")
    p.add_argument("--camera", action="append")
    p.add_argument("--since-id", type=int, default=0)
    p.set_defaults(fn=cmd_rescan_events)
    p = sub.add_parser("profile", help="(re)build a camera card from its snapshots")
    p.add_argument("camera")
    p.set_defaults(fn=cmd_profile)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
