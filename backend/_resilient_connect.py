"""Import this BEFORE any DB call to survive the rotating-egress Synapse firewall.

The client egress IP rotates across a pool; only some IPs are allowlisted, so
~2/3 of connects either get rejected (40615) or silently dropped (hang). This
patches pyodbc.connect to (1) shorten the login timeout so a blocked-IP attempt
fails in ~12s instead of hanging ~60s, and (2) retry the connect until it lands
on an allowlisted egress IP. Non-invasive: the committed db.py is untouched.
"""
import pyodbc, time, re
_orig = pyodbc.connect
_MAXTRIES = 20

def _short_timeout(cs):
    cs = re.sub(r"LoginTimeout=\d+", "LoginTimeout=12", cs)
    cs = re.sub(r"ConnectTimeout=\d+", "ConnectTimeout=12", cs)
    cs = re.sub(r"Connection Timeout=\d+", "Connection Timeout=12", cs)
    return cs

def _resilient(connstr, *a, **kw):
    if isinstance(connstr, str):
        connstr = _short_timeout(connstr)
    last = None
    for k in range(_MAXTRIES):
        try:
            c = _orig(connstr, *a, **kw)
            if k:
                print(f"[resilient-connect] connected on attempt {k+1}", flush=True)
            return c
        except Exception as e:
            last = e
            m = repr(e)
            tag = ("40615/firewall" if "40615" in m
                   else "login-timeout" if ("HYT00" in m or "timeout expired" in m.lower())
                   else m[:80])
            print(f"[resilient-connect] attempt {k+1}/{_MAXTRIES} failed ({tag}) — retrying", flush=True)
            time.sleep(1.5)
    print("[resilient-connect] exhausted retries", flush=True)
    raise last

pyodbc.connect = _resilient
print(f"[resilient-connect] patched pyodbc.connect (LoginTimeout=12, retry x{_MAXTRIES})", flush=True)
