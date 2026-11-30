import os
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import httpx
from arena_tls import server_pair


class ServerTLSTest(unittest.TestCase):
    def test_live_https_and_override(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)/'data'
            cert, key = data/'tls/server.crt', data/'tls/server.key'
            def check(directory, flags):
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1',0)); port = sock.getsockname()[1]
                proc = subprocess.Popen([sys.executable,str(Path(__file__).with_name('arena.py')),
                                         '--port',str(port),*flags],env={**os.environ,'LLAMAARENA_DATA':str(directory)},
                                        stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                try:
                    for _ in range(120):
                        if proc.poll() is not None:
                            self.fail(proc.stderr.read().decode())
                        if cert.exists():
                            try:
                                ctx = ssl.create_default_context(cafile=str(cert))
                                with httpx.Client(verify=ctx,trust_env=False,timeout=1) as client:
                                    resp = client.get(f'https://127.0.0.1:{port}/api/status')
                                self.assertEqual(resp.status_code,200); break
                            except httpx.ConnectError:
                                pass
                        time.sleep(.05)
                    else:
                        self.fail('HTTPS listener did not become ready')
                finally:
                    proc.terminate();proc.communicate(timeout=5)
            check(data,[])
            self.assertEqual(key.stat().st_mode & 0o777,0o600)
            initial=cert.read_bytes()
            check(data,[])
            self.assertEqual(cert.read_bytes(),initial)
            supplied=Path(temp)/'custom'
            check(supplied,['--ssl-certfile',str(cert),'--ssl-keyfile',str(key)])
            self.assertFalse((supplied/'tls').exists())
            with self.assertRaises(ValueError):
                server_pair(data,'localhost',cert,None)
            key.unlink()
            with self.assertRaises(OSError):
                server_pair(data,'localhost')
            self.assertEqual(cert.read_bytes(),initial)