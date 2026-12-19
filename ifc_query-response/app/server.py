"""One-user, loopback-only interface to the same read-only CastorIQ Ask service."""
import json,secrets,webbrowser,sys,time
from http.server import BaseHTTPRequestHandler, HTTPServer
from engine import ROOT,connect,ask
from inventory import open_model,Inventory,mesh
from paired import prepare,compare
import tempfile,hashlib
from urllib.parse import unquote
from pathlib import Path
WEB=Path(__file__).resolve().parent/"web"

def load_file(path,sha,name):
    engine=connect(path,sha)
    try:
        record=engine[1].ifc_files.get(status="completed")
        source=record.file.path
        m=open_model(source)
        inv=Inventory(m)
        index_s=prepare(inv)
        parts,counts=mesh(m)
        state=dict(local_ready=inv.local is not None,index_s=index_s,name=name,sha=sha,schema=m.schema_identifier,storeys=len(inv.floors),
            indexed=record.entities.count(),parts=parts,counts=counts)
        return engine,inv,source,state
    except Exception:
        engine[2].delete()
        raise

def launch(open_browser):
    cache=ROOT/'active.json'
    try:
        prev=json.loads(cache.read_text())
        engine,inv,source,state=load_file(None,prev['sha'],prev['name'])
    except Exception:
        engine=inv=source=None
        state=dict(name='Open an IFC model',sha='',schema='',storeys=0,indexed=0,parts=[],counts={})
    questions=json.loads((WEB/'examples.json').read_text(encoding='utf-8'))
    page=(WEB/'index.html').read_text(encoding='utf-8').replace('/* GEOMETRY */',(WEB/'viewer.js').read_text(encoding='utf-8'))
    key=secrets.token_urlsafe(32)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def send(self,code,body,mime='application/json'):
            data=body.encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type',mime+'; charset=utf-8')
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-src 'self' about:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            try:self.wfile.write(data)
            except (BrokenPipeError,ConnectionResetError):pass
        def do_GET(self):
            if self.headers.get('Host')!=host or self.path!='/':return self.send(404,'{}')
            self.send(200,page,'text/html')
        def do_POST(self):
            nonlocal engine,inv,source,state
            if (self.headers.get('Host')!=host or self.headers.get('Origin')!='http://'+host
                or not secrets.compare_digest(self.headers.get('X-Session',''),key)):
                return self.send(403,'{"error":"Open the link from the launcher to reconnect."}')
            # Consume small control requests before sending a large preview on Windows.
            if self.path not in ('/ask', '/upload'):
                size = self.headers.get('Content-Length', '0')
                if not size.isdecimal() or len(size)>4 or int(size)>4096:
                    return self.send(400, '{}')
                self.rfile.read(int(size))
            if self.path=='/stop':
                server.active=False
                return self.send(200,'{}')
            if self.path=='/examples':
                return self.send(200,json.dumps(questions))
            if self.path=='/state':
                return self.send(200,json.dumps(state))
            if self.path in ('/upload','/sample'):
                try:
                    if self.path == '/sample':
                        sample=ROOT.parent/'.vendor'/'CastorIQ'/'fixtures'/'benchmark'/'Ifc4_SampleHouse.ifc'
                        name=sample.name
                        data=sample.read_bytes()
                        n=len(data)
                    else:
                        n=int(self.headers.get('Content-Length',0))
                        name=Path(unquote(self.headers.get('X-Filename',''))).name
                        if not 0<n<=100*1024**2 or not name.lower().endswith('.ifc'):
                            raise ValueError()
                        data=self.rfile.read(n)
                    if len(data)!=n or b'ISO-10303-21;' not in data[:256] or b'END-ISO-10303-21;' not in data[-8192:]:
                        raise ValueError()
                    sha=hashlib.sha256(data).hexdigest()
                    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
                        p=Path(temp)/('model-'+sha[:12]+'.ifc')
                        p.write_bytes(data)
                        new=load_file(p,sha,name)
                    pending=cache.with_suffix('.tmp')
                    pending.write_text(json.dumps(dict(sha=sha,name=name)))
                    pending.replace(cache)
                except Exception as exc:
                    print('Import failed',type(exc).__name__,flush=True)
                    return self.send(400,'{"error":"Import failed. Use a valid single-project .ifc up to 100 MB and check the local index service."}')
                if inv and inv.local is not None:inv.local.db.close()
                old=engine
                engine,inv,source,state=new
                if old:old[2].delete()
                return self.send(200,'{}')
            if self.path=='/warm':
                try:
                    import urllib.request
                    req=urllib.request.Request('http://127.0.0.1:11479/api/generate',
                        data=json.dumps(dict(model="qwen3:4b-instruct",stream=False,keep_alive="30m",options={"num_ctx":8192})).encode(),
                        headers={'Content-Type':'application/json'})
                    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=160) as res:
                        json.load(res)
                    return self.send(200,'{}')
                except Exception:
                    return self.send(500,'{"error":"Preload unavailable. First question may take longer."}')
            if self.path!='/ask':return self.send(404,'{}')
            try:
                n=int(self.headers.get('Content-Length','0'))
                if not 1<=n<=4096:raise ValueError()
                body=json.loads(self.rfile.read(n))
                if not engine or body.get('sha')!=state['sha']:
                    return self.send(409,'{"error":"Model changed. Refresh the tab before asking."}')
                q=body['question'].strip()
                if not 1<=len(q)<=700:raise ValueError()
            except (ValueError,KeyError,TypeError,AttributeError):
                return self.send(400,'{"error":"Enter a question up to 700 characters."}')
            try:
                reply=compare(engine,inv,source,state['sha'],q,ask)
                self.send(200,json.dumps(reply))
            except Exception as exc:
                print('Ask request failed:',type(exc).__name__,flush=True)
                self.send(500,'{"error":"The local service could not answer. Check the terminal and retry."}')
    class LocalHTTP(HTTPServer):
        def server_bind(self):
            from socketserver import TCPServer
            TCPServer.server_bind(self)
        def get_request(self):
            sock,addr=super().get_request()
            sock.settimeout(60)
            return sock,addr
    try:
        with LocalHTTP(('127.0.0.1',0),Handler) as server:
            host='127.0.0.1:'+str(server.server_address[1])
            url='http://'+host+'/#'+key
            print('Private session URL (do not share)\n'+url,flush=True)
            print('Choose End session in the browser to close the web session.',flush=True)
            if open_browser:
                try:webbrowser.open(url)
                except Exception:print('Open the private link above in your browser.',flush=True)
            server.active=True
            server.timeout=2
            limit=time.monotonic()+3600
            while server.active and time.monotonic()<limit:
                server.handle_request()
        print('Session closed.')
    finally:
        if inv and inv.local is not None:inv.local.db.close()
        if engine:engine[2].delete()


if __name__ == "__main__":
    launch(True)
