"""Keeps one Server alive between commands. repl.py serve <port> <desktop> <root pid> [nodll] | repl.py <port> < code"""
import sys, io, contextlib, traceback
from multiprocessing.connection import Listener, Client as Connect
if sys.argv[1] == "serve":
    from drive import *
    s = Server(sys.argv[3], int(sys.argv[4]), dll="nodll" not in sys.argv); names = {"s": s, **globals()}
    with Listener(("127.0.0.1", int(sys.argv[2])), authkey=b"lab") as l:
        while True:
            with l.accept() as c:
                code = c.recv(); out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    try:
                        if code.strip() == "end": s.close()
                        else: exec(compile(code, "lab", "exec"), names)
                    except BaseException: traceback.print_exc(file=out)
                c.send(out.getvalue())
                if code.strip() == "end": break
else:
    with Connect(("127.0.0.1", int(sys.argv[1])), authkey=b"lab") as c: c.send(sys.stdin.read()); print(c.recv())
