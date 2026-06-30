"""Run build_gastank_v2.main() with connect-resilience (rotating-egress firewall).
Patches pyodbc.connect before the build's queries fire. Equivalent to
`python -m backend.build_gastank_v2` but survives the ~2/3 connect-failure rate.
"""
import sys
import backend._resilient_connect  # patches pyodbc.connect first
from backend.build_gastank_v2 import main
sys.exit(main())
