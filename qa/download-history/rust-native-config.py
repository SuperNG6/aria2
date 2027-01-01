#!/usr/bin/env python3
"""Run actual Rust service -> actual core, stubbing only the s6 uid switch.
Only run in a fresh disposable CI runner where the test created /config.
"""
import argparse,json,os,socket,subprocess,tempfile,time,urllib.request
from pathlib import Path

def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0));return s.getsockname()[1]

def main():
    p=argparse.ArgumentParser();p.add_argument("--core",required=True);p.add_argument("--helper",required=True)
    a=p.parse_args()
    config=Path("/config")
    assert (config/".history-qa-created").read_text()=="disposable-runner\n"
    core=str(Path(a.core).resolve());helper=str(Path(a.helper).resolve())
    with tempfile.TemporaryDirectory(prefix="history-config-") as td:
        root=Path(td);stub=root/"s6-setuidgid"
        stub.write_text('#!/usr/bin/env python3\nimport os,sys\nassert sys.argv[1:3]==["abc","aria2c"]\nassert "--conf-path=/config/aria2.conf" in sys.argv\nos.execv(os.environ["QA_CORE"],[os.environ["QA_CORE"],*sys.argv[3:]])\n')
        stub.chmod(0o700)
        for name,option,expected in [("missing",None,config/"download-history.db"),("empty","",None),("custom",str(config/"custom.db"),config/"custom.db")]:
            rp=port();cp=port()
            text=f"enable-rpc=true\nrpc-listen-port={rp}\nlisten-port={cp}\nenable-dht=false\nenable-dht6=false\nbt-enable-lpd=false\ndir={root}\n"
            if option is not None:text+=f"download-history-db={option}\n"
            conf=config/"aria2.conf";conf.write_text(text)
            for fname in ("download-history.db","custom.db"):
                (config/fname).unlink(missing_ok=True)
            env=os.environ.copy();env.update(PATH=str(root)+":"+env["PATH"],QA_CORE=core,
                SECRET="disposable-history-config",CACHE="0",QUIET="true",HOME=str(root))
            proc=subprocess.Popen([helper,"service","aria2"],env=env,cwd=root)
            try:
                for i in range(120):
                    try:
                        req=urllib.request.Request(f"http://127.0.0.1:{rp}/jsonrpc",
                            json.dumps({"id":1,"jsonrpc":"2.0","method":"aria2.getVersion",
                                        "params":["token:disposable-history-config"]}).encode(),{"Content-Type":"application/json"})
                        res=json.load(urllib.request.urlopen(req,timeout=1));break
                    except OSError:time.sleep(.1)
                else:raise RuntimeError("No RPC")
                assert ("Download History" in res["result"]["enabledFeatures"])==bool(expected),res
                if expected:assert expected.is_file(),expected
                else:assert not (config/"download-history.db").exists()
                assert conf.read_text()==text
                print(name,str(expected),"PASS",flush=True)
            finally:proc.terminate();proc.wait(timeout=10)
if __name__=="__main__":main()
