"""HTTPS launcher for LlamaArena; independent of outbound model TLS settings."""
import argparse
import ipaddress
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import tempfile


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise RuntimeError(f'{path} must belong to the launching account with mode 0700.')


def subject_names(host):
    names = {'DNS:localhost', 'IP:127.0.0.1', 'IP:::1'}
    for value in (socket.gethostname(), host):
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            if not re.fullmatch(r'[A-Za-z0-9.-]{1,253}', value):
                raise ValueError('Invalid hostname for self-signed certificate.')
            names.add('DNS:' + value)
        else:
            if not address.is_unspecified:
                names.add('IP:' + str(address))
    return ','.join(sorted(names))


def server_pair(data, host, cert=None, key=None):
    if bool(cert) != bool(key):
        raise ValueError('Supply both --ssl-certfile and --ssl-keyfile.')
    if not cert:
        private_dir(data)
        tls = data / 'tls'
        if not tls.exists():
            # Stage the pair together in a private directory. Never overwrite a
            # supplied or partially missing identity on startup.
            with tempfile.TemporaryDirectory(dir=data) as temp:
                stage = Path(temp) / 'tls'
                stage.mkdir(mode=0o700)
                config = Path(temp) / 'openssl.cnf'
                config.write_text('[req]\ndistinguished_name=dn\nx509_extensions=server\n'
                                  '[dn]\n[server]\nbasicConstraints=critical,CA:FALSE\n'
                                  'keyUsage=critical,digitalSignature,keyEncipherment\n'
                                  'extendedKeyUsage=serverAuth\nsubjectAltName='+subject_names(host)+'\n')
                subprocess.run(['openssl','req','-x509','-newkey','rsa:3072','-sha256','-nodes',
                                '-days','365','-subj','/CN=LlamaArena',
                                '-config',str(config),
                                '-out',str(stage/'server.crt'),'-keyout',str(stage/'server.key')],
                               check=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                (stage/'server.key').chmod(0o600)
                stage.rename(tls)
        private_dir(tls)
        cert, key = tls/'server.crt', tls/'server.key'
    # Validate supplied paths and matching key before opening a listener.
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert,key,password=lambda: '')
    return str(cert), str(key)


def serve(app, data):
    import uvicorn
    parser = argparse.ArgumentParser(description='Serve LlamaArena over HTTPS.')
    parser.add_argument('--host',default='127.0.0.1')
    parser.add_argument('--port',type=int,default=8000)
    parser.add_argument('--ssl-certfile',type=Path,help='PEM certificate chain')
    parser.add_argument('--ssl-keyfile',type=Path,help='Matching unencrypted PEM private key')
    args = parser.parse_args()
    os.umask(0o077)
    try:
        cert,key = server_pair(data,args.host,args.ssl_certfile,args.ssl_keyfile)
    except (ValueError,OSError,RuntimeError,subprocess.SubprocessError) as exc:
        parser.exit(2,f'HTTPS startup failed: {exc}\n')
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=False,
                ssl_certfile=cert, ssl_keyfile=key)