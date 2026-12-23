#!/usr/bin/env python3
"""ComputePilot Testnet preflight. No calls capable of signing/broadcasting are made."""
import argparse, datetime as dt, decimal, getpass, json, os, pathlib, re, shutil, subprocess, sys, urllib.error, urllib.parse, urllib.request
GENESIS = "0x918abd58fb16306b30ef3886514cfaebffecb4de43e82b6f8ec4795c43cfd800"
RPC = "https://testnet.flop.network/"
CATALOG = "https://gateway.testnet.flop.network/v1/models"
MAILBOX = "https://mailbox.testnet.flop.network"
ADDRESS = re.compile(r"5[1-9A-HJ-NP-Za-km-z]{47}\Z")
HASH = re.compile(r"0x[0-9a-fA-F]{64}\Z")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:-]{0,127}\Z")
CAP = decimal.Decimal("2")
PIN = "0.13.0"

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl): return None
HTTP = urllib.request.build_opener(NoRedirect())
def get_json(url, body=None):
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers={"Accept":"application/json","Content-Type":"application/json","User-Agent":"ComputePilot-testnet-preflight/1"})
    with HTTP.open(req, timeout=12) as r:
        if r.status != 200: raise ValueError("Non-200 response")
        data = r.read(4_000_001)
    if len(data)>4_000_000: raise ValueError("Response exceeded limit")
    obj=json.loads(data)
    if not isinstance(obj,dict): raise ValueError("Invalid response")
    return obj
def rpc(method, params=None):
    q = get_json(RPC, {"jsonrpc":"2.0","id":1,"method":method,"params":params or []})
    if q.get("id")!=1 or "error" in q or "result" not in q: raise ValueError("Invalid RPC result")
    return q["result"]
def cap(value):
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]{1,18})?",value): raise ValueError("Invalid FLOP amount")
    n=decimal.Decimal(value)
    if not 0<n<=CAP: raise ValueError("Choose a positive escrow at most 2 test FLOP")
    return format(n,"f")
def catalog():
    entries=get_json(CATALOG).get("data")
    if not isinstance(entries,list): raise ValueError("Catalog did not contain model data")
    out=[]
    for x in entries:
        if not isinstance(x,dict): continue
        slug=x.get("id"); meta=x.get("x-flop")
        if not isinstance(slug,str) or not MODEL.fullmatch(slug) or not isinstance(meta,dict): continue
        h=meta.get("model_hash"); p=meta.get("precision")
        if isinstance(h,str) and HASH.fullmatch(h) and type(p) is int and 0<=p<=5:
            out.append({"id":slug,"modelHash":h,"precision":p})
    return out
def safe_env():
    return {k:os.environ[k] for k in ("PATH","HOME","USER","LOGNAME","TMPDIR","LANG","LC_ALL","HTTPS_PROXY","HTTP_PROXY","NO_PROXY","https_proxy","http_proxy","no_proxy") if k in os.environ}
def cli_path(value):
    if value: return str(pathlib.Path(value).expanduser().resolve(strict=True))
    candidate=pathlib.Path.home()/"flop-agent/node_modules/.bin/flop"
    if candidate.is_file(): return str(candidate)
    return shutil.which("flop")
def cli_json(cli, args, password=None):
    env=safe_env()
    if password is not None: env["COMPUTEPILOT_KEY_PASSWORD"]=password
    proc=subprocess.run([cli,"--network","testnet","--rpc", "wss://testnet.flop.network/", "--rpc-timeout","15000",*args],env=env,capture_output=True,text=True,timeout=65,check=False)
    if proc.returncode != 0: raise ValueError("FLOP CLI returned an error; no paid request was submitted")
    x=json.loads(proc.stdout)
    if not isinstance(x,dict): raise ValueError("Invalid CLI result")
    return x
def verified_offers(cli, miner, model, amount):
    return cli_json(cli,["--offline","session","offers","--indexer",MAILBOX,
        "--miner",miner,"--model-hash",model["modelHash"],"--precision",str(model["precision"]),
        "--max-flop",amount,"--json"])
def quote_command(cli, keystore, miner, model, endpoint, amount, prompt, password):
    # --quote is mandatory. This helper NEVER calls paid session run.
    return cli_json(cli,["--offline","--keystore",keystore,"--password-env","COMPUTEPILOT_KEY_PASSWORD",
       "session","run","--miner",miner,"--model",model,"--endpoint",endpoint,"--indexer",MAILBOX,
       "--via","offer","--max-flop",amount,"--max-tokens","32","--prompt",prompt,"--quote","--json"],password)
def endpoint_ok(s):
    x=urllib.parse.urlsplit(s)
    return x.scheme=="https" and x.hostname and not x.username and not x.password and x.path in ("","/") and not x.query and not x.fragment
def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--public-address",help="Public testnet SS58 address, never seed")
    p.add_argument("--model",default="qwen/qwen3-8b")
    p.add_argument("--miner",help="Independently selected miner's public address")
    p.add_argument("--escrow",default="1")
    p.add_argument("--cli",help="Official local FLOP executable")
    p.add_argument("--quote",action="store_true")
    p.add_argument("--endpoint",help="Independently authenticated miner HTTPS origin")
    p.add_argument("--keystore",help="Local encrypted testnet keystore path; never uploaded")
    p.add_argument("--prompt",default="Give me three names for a night-market fruit shop.")
    a=p.parse_args(argv)
    report={"schema":"computepilot-testnet-preflight-v1","checkedAt":dt.datetime.now(dt.timezone.utc).isoformat(),"network":"FLOP Testnet","genesisVerified":False,"models":[],"mailbox":"not checked","offers":None,"quote":None,"paidRequest":False,"blockers":[]}
    try:
        amount=cap(a.escrow)
        for x in (a.public_address,a.miner):
            if x is not None and not ADDRESS.fullmatch(x): raise ValueError("Invalid public SS58 address format")
        if a.public_address and a.miner and a.public_address==a.miner: raise ValueError("Do not route to your own wallet/miner")
        if not MODEL.fullmatch(a.model): raise ValueError("Invalid model slug")
        if rpc("chain_getBlockHash",[0])!=GENESIS: raise ValueError("Testnet genesis mismatch")
        head=rpc("chain_getFinalizedHead")
        if not isinstance(head,str) or not HASH.fullmatch(head): raise ValueError("Invalid finalized head")
        version=rpc("state_getRuntimeVersion",[head])
        if version.get("specName")!="flop-testnet": raise ValueError("Runtime identity mismatch")
        header=rpc("chain_getHeader",[head])
        report.update(genesisVerified=True,finalizedBlock=int(header["number"],16),runtime=version.get("specVersion"))
        models=catalog(); report["models"]=[m["id"] for m in models]
        match=[m for m in models if m["id"]==a.model]
        if len(match)!=1: raise ValueError("Selected model is missing or ambiguous; choose one returned by the catalog")
        data=get_json(MAILBOX+"/api/session-offers?limit=5").get("data")
        if not isinstance(data,list): raise ValueError("Mailbox returned invalid data")
        report["mailbox"]="reachable"; report["mailboxSampleCount"]=len(data)
        cli=cli_path(a.cli)
        if not cli: raise ValueError("No official local FLOP CLI found")
        if a.public_address:
            b=cli_json(cli,["--offline","balance",a.public_address,"--json"])
            # Project only explicit public balance fields; never arbitrary CLI output.
            raw=b.get("free")
            if isinstance(raw,str) and re.fullmatch(r"[0-9]{1,39}",raw):
                qty=int(raw); report["balanceFreeFlop"]=str(qty//10**18)+("." + str(qty%10**18).zfill(18).rstrip("0") if qty%10**18 else "")
        if not a.miner: raise ValueError("Select a publicly opted-in independent miner before checking its signed offers")
        o=verified_offers(cli,a.miner,match[0],amount)
        rows=o.get("offers")
        if not isinstance(rows,list): raise ValueError("Invalid signed-offer response")
        report["offers"]=len(rows)
        if not rows: raise ValueError("No matching signed offer at this cap")
        if not a.quote: raise ValueError("Signed offers found; endpoint proof and a local fee quote are still required")
        if not a.endpoint or not endpoint_ok(a.endpoint) or not a.keystore or not a.public_address:
            raise ValueError("Quote requires selected HTTPS endpoint, local keystore, and expected public address")
        # Refuse unrecognised CLI: an older build might not honor --quote.
        version=subprocess.run([cli,"--version"],env=safe_env(),capture_output=True,text=True,timeout=8,check=True).stdout.strip()
        if version!=PIN: raise ValueError("Quote requires pinned official FLOP CLI 0.13.0")
        path=pathlib.Path(a.keystore).expanduser().resolve(strict=True)
        if not path.is_file() or path.stat().st_size>65536: raise ValueError("Invalid local keystore")
        # Read only on the owner's computer; require encrypted JSON and expected public address.
        j=json.loads(path.read_text())
        if j.get("address")!=a.public_address or "scrypt" not in j.get("encoding",{}).get("type",[]):
            raise ValueError("Encrypted keystore must match the expected public address")
        del j
        if not sys.stdin.isatty(): raise ValueError("Use a private local terminal for the quote")
        password=getpass.getpass("Local encrypted keystore password (not saved): ")
        try: q=quote_command(cli,str(path),a.miner,a.model,a.endpoint,amount,a.prompt[:300],password)
        finally: del password
        opening=q.get("opening",q)
        report["quote"]={k:v for k,v in opening.items() if k in ("open_call","balance_flop","required_flop","escrow_flop","max_opening_fee_flop","affordable","refund_fee_flop","refund_fee_covered","fee_multiplier_allowed") and isinstance(v,(str,int,float,bool))}
        if not report["quote"]: raise ValueError("No usable quote returned")
        report["blockers"].append("Preflight/quote only. Verify fresh endpoint proof and exact offer before any paid action.")
    except (ValueError,KeyError,TypeError,OSError,urllib.error.URLError,subprocess.SubprocessError) as exc:
        # Avoid echoing network bodies, subprocess stderr, local credential path or password.
        report["blockers"].append(str(exc) if type(exc) is ValueError and not isinstance(exc,json.JSONDecodeError) else "Connection, local file, or response validation failed")
    print(json.dumps(report,indent=2))
    return 0 if report["genesisVerified"] and report["offers"] and report["quote"] else 1
if __name__=="__main__": sys.exit(main())
