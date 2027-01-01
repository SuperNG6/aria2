#!/usr/bin/env python3
# Run the repository's Chromium+RPC scenarios using local native binaries,
# changing only environment-specific addresses and paths (no Docker).
import argparse, json, os, pathlib, socket, subprocess, tempfile, time, urllib.request

p=argparse.ArgumentParser()
p.add_argument("--binary",required=True)
p.add_argument("--dist",required=True)
p.add_argument("--label",required=True)
p.add_argument("--repo-test",required=True)
p.add_argument("--browser",required=True)
p.add_argument("--module",required=True)
p.add_argument("--result",required=True)
p.add_argument("--workdir",required=True)
args=p.parse_args()
root=pathlib.Path(tempfile.mkdtemp(prefix="js-local-",dir=args.workdir))
binary=str(pathlib.Path(args.binary).resolve())
secret="qa-secret"
def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        return sock.getsockname()[1]
def rpc(rpc_port, method):
    data=json.dumps({"jsonrpc":"2.0","id":1,"method":method,"params":["token:"+secret]}).encode()
    q=urllib.request.Request(f"http://127.0.0.1:{rpc_port}/jsonrpc",data,{"Content-Type":"application/json"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(q,timeout=2) as res:
        return json.load(res)["result"]
a=root/"a"; s=root/"s"; t=root/"torrents"
for d in [a,s,t]:
    d.mkdir()
ap,sp,atr,str_,wp=(port() for _ in range(5))
base_url=f"http://127.0.0.1:{wp}"
processes=[]
def start(d,rp,pp,seed):
    opts=[binary,"--no-conf","--enable-rpc=true","--rpc-listen-all=false","--rpc-allow-origin-all=true",
          f"--rpc-listen-port={rp}",f"--rpc-secret={secret}",f"--dir={d}",f"--listen-port={pp}",
          "--enable-dht=false","--enable-dht6=false","--disable-ipv6=true","--enable-peer-exchange=false",
          "--bt-enable-lpd=false","--file-allocation=none","--max-concurrent-downloads=20",
          "--max-tries=1","--retry-wait=0","--console-log-level=warn",
          "--bt-tracker-interval=1","--seed-ratio=0",
          "--seed-time="+("30" if seed else "0")]
    log=(d/"console.log").open("wb")
    env={k:v for k,v in os.environ.items() if not k.lower().endswith("_proxy")}
    env["HOME"]=str(d)
    proc=subprocess.Popen(opts,env=env,cwd=d,stdout=log,stderr=subprocess.STDOUT)
    log.close()
    processes.append(proc)
    until=time.monotonic()+15
    while time.monotonic()<until:
        if proc.poll() is not None:
            raise RuntimeError((d/"console.log").read_text())
        try:
            rpc(rp,"aria2.getVersion")
            return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("RPC timeout "+str(d))

try:
    start(a,ap,atr,False); start(s,sp,str_,True)
    src=pathlib.Path(args.repo_test).read_text()
    replacements={
        "const WEB = 'http://' + prefix + '-web:8080';":f"const WEB = {json.dumps(base_url)};",
        "const PAGE = 'http://127.0.0.1:8080';":f"const PAGE = {json.dumps(base_url)};",
        "const A = {name: 'A', host: prefix + '-a', dir: '/data/a/downloads'};":f"const A = {{name:'A',host:'127.0.0.1',port:{ap},dir:{json.dumps(str(a))}}};",
        "const S = {name: 'S', host: prefix + '-s', dir: '/data/s'};":f"const S = {{name:'S',host:'127.0.0.1',port:{sp},dir:{json.dumps(str(s))}}};",
        "const TORRENTS = '/data/torrents';":f"const TORRENTS = {json.dumps(str(t))};",
        "target.host + ':6800/jsonrpc'":"target.host + ':' + target.port + '/jsonrpc'",
        "rpcPort: '6800'":"rpcPort: String(A.port)",
        "server.listen(8080, '0.0.0.0', resolve)":f"server.listen({wp}, '127.0.0.1', resolve)",
        "chromium.launch({headless: true})":"chromium.launch({headless: true, executablePath: process.env.ARIANG_BROWSER_EXECUTABLE})",
    }
    for before,after in replacements.items():
        if before not in src: raise RuntimeError("source changed: "+before)
        src=src.replace(before,after)
    script=root/"real-aria2-bt-local.cjs";script.write_text(src)
    env=dict(os.environ,ARIANG_PLAYWRIGHT_MODULE=str(pathlib.Path(args.module).resolve()),
             ARIANG_BROWSER_EXECUTABLE=str(pathlib.Path(args.browser).resolve()))
    result=subprocess.run(["node",str(script),args.label,str(pathlib.Path(args.dist).resolve()),
                           str(pathlib.Path(args.result).resolve())],env=env,timeout=1200)
    raise SystemExit(result.returncode)
finally:
    for process in processes:
        if process.poll() is None:
            process.terminate()
            try: process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait()
    print("isolated fixture:",root,flush=True)
