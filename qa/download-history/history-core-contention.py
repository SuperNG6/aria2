#!/usr/bin/env python3
"""Measure real core RPC probe gaps during a short-held SQLite writer lock and
a second active throttled transfer. No user data or NAS access."""
import argparse
import hashlib
import http.server
import json
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

PAYLOAD = b'controlled-history-transfer' * 200000
SMALL = b'history-terminal' * 100
def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--binary",required=True)
    p.add_argument("--report",required=True)
    args=p.parse_args()
    binpath=str(Path(args.binary).resolve())
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_GET(self):
            blob=SMALL if '/small' in self.path else PAYLOAD
            self.send_response(200); self.send_header("Content-Length",str(len(blob)));self.end_headers()
            self.wfile.write(blob)
    server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    web=f"http://127.0.0.1:{server.server_port}"
    results=[]
    try:
        for scenario in ("baseline","writer_lock"):
            with tempfile.TemporaryDirectory(prefix="history-lock-") as directory:
                root=Path(directory); dbfile=root/"history.db"; rpcport=port()
                log=(root/"console.log").open("wb")
                proc=subprocess.Popen([binpath,"--no-conf","--enable-rpc=true",f"--rpc-listen-port={rpcport}",
                    "--rpc-secret=local-only","--enable-dht=false","--enable-dht6=false","--bt-enable-lpd=false",
                    f"--listen-port={port()}",f"--dir={root}",f"--download-history-db={dbfile}",
                    "--max-download-limit=512K","--max-concurrent-downloads=4"],cwd=root,stdout=log,stderr=subprocess.STDOUT)
                def rpc(method,*params):
                    req=urllib.request.Request(f"http://127.0.0.1:{rpcport}/jsonrpc",
                        json.dumps({"id":1,"jsonrpc":"2.0","method":"aria2."+method,
                            "params":["token:local-only",*params]}).encode(),{"Content-Type":"application/json"})
                    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=3) as r:
                        resp=json.load(r)
                    assert "result" in resp,resp
                    return resp["result"]
                def wait(fn,timeout=20):
                    end=time.monotonic()+timeout
                    while time.monotonic()<end:
                        try:
                            result=fn()
                            if result:return result
                        except (OSError,urllib.error.URLError):pass
                        time.sleep(.05)
                    raise RuntimeError("Timed out")
                lock=None; done=threading.Event(); probes=[]; errors=[]
                def probe():
                    previous=time.monotonic()
                    while not done.is_set():
                        t=time.monotonic()
                        try:
                            rpc("getGlobalStat")
                            e=time.monotonic()
                            probes.append(((e-t)*1000,(e-previous)*1000))
                            previous=e
                        except Exception as exc:
                            errors.append(str(exc))
                        done.wait(.01)
                try:
                    wait(lambda:rpc("getVersion"))
                    t=time.monotonic()
                    long=rpc("addUri",[web+"/large-"+scenario],{"out":"large.bin"})
                    wait(lambda:int(rpc("tellStatus",long)["completedLength"])>200000)
                    thread=threading.Thread(target=probe,daemon=True);thread.start()
                    time.sleep(.2)
                    if scenario=="writer_lock":
                        lock=sqlite3.connect(dbfile)
                        lock.execute("BEGIN IMMEDIATE")
                    short=rpc("addUri",[web+"/small-"+scenario],{"max-download-limit":"0","out":"small.bin"})
                    wait(lambda:rpc("tellStatus",short)["status"]=="complete")
                    # Keep lock through actual terminal event; no history query while lock is held.
                    time.sleep(.15)
                    if lock:
                        lock.rollback();lock.close();lock=None
                    wait(lambda:rpc("tellStatus",long)["status"]=="complete")
                    elapsed=time.monotonic()-t;done.set();thread.join(timeout=5)
                    assert not errors,errors
                    assert hashlib.sha256((root/"large.bin").read_bytes()).digest()==hashlib.sha256(PAYLOAD).digest()
                    assert (root/"small.bin").read_bytes()==SMALL
                    history=rpc("getDownloadHistory",{})["items"]
                    assert any(row["gid"]==long for row in history)
                    assert any(row["gid"]==short for row in history)==(scenario=="baseline"),history
                    result={"scenario":scenario,"transfer_seconds":round(elapsed,3),
                        "download_bytes":len(PAYLOAD),"effective_kib_per_s":round(len(PAYLOAD)/elapsed/1024,1),
                        "probes":len(probes),"max_rpc_ms":round(max(a for a,b in probes),2),
                        "max_probe_gap_ms":round(max(b for a,b in probes),2),
                        "short_history_recorded":scenario=="baseline","rpc_errors":errors}
                    results.append(result)
                    print(json.dumps(result),flush=True)
                finally:
                    done.set()
                    if lock:lock.rollback();lock.close()
                    proc.terminate();proc.wait(timeout=8);log.close()
        Path(args.report).write_text(json.dumps(results,indent=2))
    finally:server.shutdown();server.server_close()
if __name__=="__main__":main()
