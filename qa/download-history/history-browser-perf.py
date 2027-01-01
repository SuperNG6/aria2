#!/usr/bin/env python3
"""Actual Chromium + actual core. Large history data is explicitly a synthetic scale fixture."""
import argparse
import base64
import http.server
import json
import hashlib
import os
from pathlib import Path
import socket
import sqlite3
import statistics
import subprocess
import tempfile
import threading
import time
import urllib.request
from playwright.sync_api import sync_playwright

def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--binary", required=True)
    p.add_argument("--dist", required=True)
    p.add_argument("--browser", required=True)
    p.add_argument("--report", required=True)
    p.add_argument("--screenshot")
    args = p.parse_args()
    work = Path(tempfile.mkdtemp(prefix="history-qa-"))
    database = work / "history.db"
    rpc_port = port()
    bind = "127.0.0.1"
    secret = "disposable-history-perf"
    addr = f"http://{bind}:{rpc_port}/jsonrpc"
    proc = None
    server = None
    log = (work / "core.log").open("wb")
    def start():
        nonlocal proc
        proc = subprocess.Popen([str(Path(args.binary).resolve()), "--no-conf",
            "--enable-rpc=true", "--rpc-allow-origin-all=true",
            f"--rpc-listen-port={rpc_port}", f"--rpc-secret={secret}",
            "--enable-dht=false", "--enable-dht6=false", "--bt-enable-lpd=false",
            "--disable-ipv6=true", f"--listen-port={port()}", f"--dir={work}",
            f"--download-history-db={database}", "--max-download-result=0"],
            cwd=work, stdout=log, stderr=subprocess.STDOUT)
        for _ in range(150):
            try:
                assert "Download History" in rpc("getVersion")["enabledFeatures"]
                return
            except (OSError, urllib.error.URLError):
                time.sleep(.1)
        raise RuntimeError("Core not ready")
    def stop():
        if proc and proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
    def rpc(method, *params):
        req = urllib.request.Request(addr, json.dumps({"jsonrpc": "2.0", "id": 1,
            "method": "aria2."+method, "params": ["token:"+secret, *params]}).encode(),
            {"Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5) as res:
            response = json.load(res)
        assert "result" in response, response
        return response["result"]
    def procstat():
        status = {}
        for line in Path(f"/proc/{proc.pid}/status").read_text().splitlines():
            key, _, value = line.partition(":")
            if key in ("VmRSS", "VmHWM", "Threads"):
                status[key] = int(value.split()[0])
        # comm can contain spaces, split only after last closing ')' in /proc/PID/stat.
        stat = Path(f"/proc/{proc.pid}/stat").read_text().rsplit(")", 1)[1].split()
        status["cpu_ticks"] = int(stat[11]) + int(stat[12])
        status["fds"] = len(list(Path(f"/proc/{proc.pid}/fd").iterdir()))
        return status
    try:
        start()
        stop()
        # Populate a scale fixture using the actual initialized schema.
        # These are not claimed as 10,000 real completed downloads.
        now = int(time.time()*1000)
        with sqlite3.connect(database) as db:
            db.executemany("INSERT INTO history_tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                (i, f"{i:016x}", f"测试电影 {i:05d}", 'bt',
                 'completed', now - (10000-i)*60000, str(work),
                 8*1024*1024, 7*1024*1024, 7*1024*1024, "", 0, 10, 8)
                for i in range(1,10001)))
            db.executemany("INSERT INTO history_files VALUES (?,?,?,?,?,?)", (
                (i, j, f"目录 {i}/文件 {j}.bin", 524288, 524288 if j <= 8 else 0, int(j <= 8))
                for i in range(1,10001) for j in range(1,11)))
        start()
        queries = {}
        for label, opts in [("first_page", {"limit":50}), ("name_search", {"query":"测试电影 09000"}),
                            ("file_search", {"query":"目录 9000/文件 7.bin"}), ("no_match", {"query":"not-found-value"})]:
            samples = []
            for _ in range(15):
                start_t = time.perf_counter()
                result = rpc("getDownloadHistory", opts)
                samples.append((time.perf_counter() - start_t)*1000)
                assert len(result["items"]) <= 50
            queries[label] = {"p50_ms":round(statistics.median(samples),2),
                              "p95_ms":round(sorted(samples)[-2],2)}
        assert len(rpc("getDownloadHistory",{"limit":50})["items"]) == 50
        # Serve actual compiled UI, configure the current profile through its normal startup storage.
        dist = str(Path(args.dist).resolve())
        payload = b"0123456789abcdef" * (6*1024*1024//16)
        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self,*a,**kw): super().__init__(*a,directory=dist,**kw)
            def log_message(self,*a): pass
            def do_GET(self):
                if self.path.startswith("/qa-payload"):
                    self.send_response(200)
                    self.send_header("Content-Length",str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                else:
                    super().do_GET()
        server = http.server.ThreadingHTTPServer((bind,0),Handler)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        web = f"http://{bind}:{server.server_port}/"
        requests = []
        errors = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=args.browser,headless=True,args=["--no-sandbox"])
            context = browser.new_context(viewport={"width":1280,"height":800},timezone_id="Asia/Shanghai")
            context.add_init_script(script="localStorage.setItem('AriaNg.Options',"+json.dumps(json.dumps({
                "language":"en","theme":"light","rpcHost":bind,"rpcPort":str(rpc_port),
                "protocol":"http","httpMethod":"POST","rpcInterface":"jsonrpc","secret":base64.b64encode(secret.encode()).decode()
            }))+");")
            page = context.new_page()
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith("http://127.0.0.1:") else route.abort())
            page.on("pageerror",lambda error: errors.append(str(error)))
            def req(request):
                try:
                    data = request.post_data_json
                    if data and isinstance(data,dict) and data.get("method"):
                        requests.append(data["method"])
                except Exception:
                    pass
            page.on("request",req)
            page.goto(web+"#!/downloading")
            page.locator('a[href="#!/history"]').wait_for(state="visible",timeout=20000)
            session = context.new_cdp_session(page)
            session.send("Performance.enable")
            def sample():
                return {m["name"]:m["value"] for m in session.send("Performance.getMetrics")["metrics"]}
            def hist_requests():
                return sum("DownloadHistory" in m for m in requests)
            before = hist_requests()
            page.wait_for_timeout(5000)
            assert hist_requests()==before, requests
            base1,core1=sample(),procstat()
            page.wait_for_timeout(10000)
            base2,core2=sample(),procstat()
            page.locator('a[href="#!/history"]').click()
            page.get_by_text("测试电影 10000",exact=True).wait_for(timeout=20000)
            assert page.locator("tbody tr").count()==50
            assert hist_requests() == before+1
            first_count = hist_requests()
            if args.screenshot: page.screenshot(path=args.screenshot,full_page=True)
            hist1, hcore1=sample(),procstat()
            page.wait_for_timeout(10000)
            hist2, hcore2=sample(),procstat()
            assert hist_requests()==first_count, requests
            page.get_by_role("button",name="Next",exact=True).click()
            page.get_by_text("测试电影 09950",exact=True).wait_for(timeout=10000)
            assert page.locator("tbody tr").count()==50
            page.get_by_text("测试电影 09950",exact=True).click()
            page.get_by_text("目录 9950/文件 1.bin",exact=True).wait_for(timeout=10000)
            assert page.locator("tbody tr").count()==10
            page.get_by_role("button",name="Close",exact=True).click()
            query=page.locator('form[ng-submit="searchHistory()"] input[type="search"]')
            query.fill("目录 9000/文件 7.bin")
            page.locator('form[ng-submit="searchHistory()"] button[type="submit"]').click()
            page.get_by_text("测试电影 09000",exact=True).wait_for(timeout=10000)
            assert page.locator("tbody tr").count()==1
            page.locator('tbody tr input[type="checkbox"]').check()
            page.get_by_role("button",name="Delete selected history (1)").click()
            page.locator('.sweet-alert.visible button.confirm').wait_for(state="visible")
            page.wait_for_timeout(400)
            page.locator('.sweet-alert.visible button.confirm').click()
            try:
                page.get_by_text("No download history matches.",exact=True).wait_for(timeout=10000)
            except Exception:
                print("DEBUG requests",requests[-20:], "errors", errors, "matching",rpc("getDownloadHistory",{"query":"目录 9000/文件 7.bin"}),flush=True)
                print("DEBUG body",page.locator("body").inner_text()[-4000:],flush=True)
                page.screenshot(path=str(Path(args.report).with_suffix(".failure.png")),full_page=True)
                raise
            assert not rpc("getDownloadHistory",{"query":"目录 9000/文件 7.bin"})["items"]
            page.locator('a[href="#!/downloading"]').click()
            after=hist_requests()
            page.wait_for_timeout(5000)
            assert hist_requests()==after
            def transfer(label,browse):
                metric1,stats1=sample(),procstat()
                t=time.monotonic()
                rpc("addUri",[web+"qa-payload-"+label],{"out":label+".bin","max-download-limit":"1M"})
                if browse:
                    page.locator('a[href="#!/history"]').click()
                    page.locator("tbody tr").first.wait_for(timeout=15000)
                    for _ in range(2):
                        page.get_by_role("button",name="Next",exact=True).click()
                        page.locator("tbody tr").first.wait_for(timeout=10000)
                    page.locator("tbody tr button.history-name").first.click()
                    page.locator("table tbody tr").first.wait_for(timeout=10000)
                deadline=time.monotonic()+25
                while int(rpc("getGlobalStat")["numActive"]) or int(rpc("getGlobalStat")["numWaiting"]):
                    if time.monotonic()>deadline: raise RuntimeError("Transfer timed out")
                    page.wait_for_timeout(100)
                duration=time.monotonic()-t
                assert hashlib.sha256((work/(label+".bin")).read_bytes()).digest()==hashlib.sha256(payload).digest()
                metric2, stats2 = sample(),procstat()
                return {"seconds":round(duration,3),"bytes":len(payload),
                        "effective_kib_s":round(len(payload)/duration/1024,2),
                        "core_cpu_ticks_delta":stats2["cpu_ticks"]-stats1["cpu_ticks"],
                        "browser_task_duration_ms":round((metric2["TaskDuration"]-metric1["TaskDuration"])*1000,2)}
            transfer_results={"active_download_default_view":transfer("baseline",False),
                              "active_download_history_browsing":transfer("history",True)}
            page.close()
            # Core can still query DB after the browser has gone.
            assert len(rpc("getDownloadHistory",{"limit":50})["items"])==50
            browser.close()
            def runtime(a,b,c,d):
                return {"task_duration_delta_ms":round((b["TaskDuration"]-a["TaskDuration"])*1000,2),
                    "js_heap_used":int(b["JSHeapUsedSize"]), "dom_nodes":int(b["Nodes"]),
                    "core_cpu_ticks_delta":d["cpu_ticks"]-c["cpu_ticks"],"core_rss_kib":d["VmRSS"],
                    "core_fds":d["fds"]}
            result={"synthetic_rows":10000,"synthetic_file_rows":100000,"db_bytes":database.stat().st_size,
                    "queries":queries,"browser_idle_baseline_10s":runtime(base1,base2,core1,core2),
                    "browser_history_idle_10s":runtime(hist1,hist2,hcore1,hcore2),
                    "history_rpc_while_outside_route":0,"history_rpc_while_idle":0,
                    "history_rpc_total_before_transfer":after,"page_errors":errors,"transfer_comparison":transfer_results}
            assert not errors, errors
            Path(args.report).write_text(json.dumps(result,ensure_ascii=False,indent=2))
            print(json.dumps(result,ensure_ascii=False,indent=2))
    finally:
        stop()
        log.close()
        if server: server.shutdown(); server.server_close()
        import shutil
        shutil.rmtree(work,ignore_errors=True)

if __name__=="__main__": main()
