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

# 2026-08-03: was 12s. A HEALTHY connect to Synapse through ActiveDirectoryInteractive
# measured 40.5s end-to-end (token acquisition + handshake), so a 12s cap made every
# attempt fail on its own deadline rather than on the firewall — the refresh looked
# "stuck on step 1/5" while actually burning all 20 retries. A blocked IP still fails
# fast regardless of this value: 40615 is an explicit server REJECT, not a timeout, so
# raising the ceiling costs nothing on the reject path and only helps the
# silently-dropped path.
_LOGIN_TIMEOUT = 45

def _short_timeout(cs):
    cs = re.sub(r"LoginTimeout=\d+", f"LoginTimeout={_LOGIN_TIMEOUT}", cs)
    cs = re.sub(r"ConnectTimeout=\d+", f"ConnectTimeout={_LOGIN_TIMEOUT}", cs)
    cs = re.sub(r"Connection Timeout=\d+", f"Connection Timeout={_LOGIN_TIMEOUT}", cs)
    return cs

def _backoff(k):
    """Escalating sleep, capped. A FIXED 1.5s sleep was the real defect: DNS
    flaps ('No such host is known', 11001) and 40615 rejects fail INSTANTLY, so
    all 20 attempts burned in ~30s and the step died while the network was still
    only 1 minute into a multi-minute flap (observed 2026-08-03: user_breakdown
    exhausted 20/20 at 11:05, yet DNS + TCP 1433 were healthy again by 11:06).
    This schedule spans ~6 min across 20 attempts instead of ~30s."""
    return min(1.5 * (1.55 ** k), 30.0)


def _resilient(connstr, *a, **kw):
    if isinstance(connstr, str):
        connstr = _short_timeout(connstr)
    last = None
    t_start = time.time()
    for k in range(_MAXTRIES):
        try:
            c = _orig(connstr, *a, **kw)
            if k:
                print(f"[resilient-connect] connected on attempt {k+1} "
                      f"after {time.time()-t_start:.0f}s", flush=True)
            return c
        except Exception as e:
            last = e
            m = repr(e)
            tag = ("40615/firewall" if "40615" in m
                   else "DNS/11001" if ("11001" in m or "No such host" in m)
                   else "login-timeout" if ("HYT00" in m or "timeout expired" in m.lower())
                   else m[:80])
            if k == _MAXTRIES - 1:
                break
            nap = _backoff(k)
            print(f"[resilient-connect] attempt {k+1}/{_MAXTRIES} failed ({tag}) "
                  f"— retrying in {nap:.0f}s", flush=True)
            time.sleep(nap)
    print(f"[resilient-connect] exhausted {_MAXTRIES} retries over "
          f"{time.time()-t_start:.0f}s", flush=True)
    raise last

pyodbc.connect = _resilient
print(f"[resilient-connect] patched pyodbc.connect (LoginTimeout={_LOGIN_TIMEOUT}, "
      f"retry x{_MAXTRIES})", flush=True)
# RUN IN THE FOREGROUND. Authentication=ActiveDirectoryInteractive needs an
# interactive window station to surface its MFA prompt; from a detached/background
# process the first connect blocks forever with NO retry log line at all (the giveaway
# — a firewall problem always prints "attempt k/20 failed"). 2026-08-03 cost ~15 min.
