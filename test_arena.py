import json
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import arena


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if body['messages'][0]['content'] == 'single slot':
            if not self.server.slot.acquire(blocking=False):
                self.send_error(503)
                return
            try:
                time.sleep(.1)
            finally:
                self.server.slot.release()
        if (self.path != '/v1/chat/completions' or self.headers.get('Authorization') != 'Bearer private'
                or body['messages'][0]['content'] == 'fail'):
            self.send_error(400)
            return
        self.send_response(200)
        self.end_headers()
        if body['messages'][0]['content']=='reasoning budget test':
            self.server.requests.append(body)
            if body['model']=='qwen3.5:9b' and body.get('reasoning_effort')!='none':
                self.wfile.write(b'{"choices":[{"message":{"content":"","reasoning":"hidden"},"finish_reason":"length"}]}')
                return
        if body['messages'][0]['content']=='sensitive prompt':
            choice = ({'message':{'content':None,'reasoning_content':'private thoughts'},'finish_reason':'length'}
                      if not body.get('max_tokens') else {'message':{'content':[{'type':'text','text':'fixture-final-text-7429'}]}})
            self.wfile.write(json.dumps({'choices':[choice]}).encode());return
        self.wfile.write(json.dumps({'choices':[{'message':{'content':'Mock answer'}}]}).encode())


class ArenaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = patch.object(arena, 'DATA', Path(tmp.name))
        data.start()
        self.addCleanup(data.stop)
        self.c = TestClient(arena.app, base_url='https://testserver')
        self.enterContext(self.c)
        self.c.headers['X-Arena-UI'] = '1'
        self.provider = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
        threading.Thread(target=self.provider.serve_forever, daemon=True).start()
        self.addCleanup(self.provider.server_close)
        self.addCleanup(self.provider.shutdown)

    def login(self):
        with patch('arena.pam.pam') as factory:
            factory.return_value.authenticate.return_value = True
            self.assertEqual(self.c.post('/ui/login',json={'password':'test'}).status_code,200)
            factory.return_value.authenticate.assert_called_once_with(arena.OWNER,'test',service='login',resetcreds=False)

    def test_project_credits_on_every_page(self):
        footer = (arena.STATIC / 'footer.html').read_text().strip()
        for path in ['/', '/admin', '/results', '/docs']:
            with self.subTest(path=path):
                self.assertIn(footer, self.c.get(path).text)
        for asset in ['bmftr.png', 'forschung-an-haw.png']:
            self.assertEqual(self.c.get('/static/' + asset).headers['content-type'], 'image/png')

    def add(self,i):
        return self.c.post('/ui/models',json={'model':str(i),'name':f'Model {i}','url':f'http://127.0.0.1:{self.provider.server_port}/v1','key':'private'})

    def test_auth_and_capacity(self):
        self.assertEqual(self.add(1).status_code,401)
        with patch('arena.pam.pam') as factory:
            factory.return_value.authenticate.return_value=False
            self.assertEqual(self.c.post('/ui/login',json={'password':'wrong'}).status_code,401)
        self.login()
        for i in range(5):
            self.assertEqual(self.add(i).status_code,201)
        self.assertEqual(self.add(5).status_code,409)
        self.assertNotIn('private',self.c.get('/ui/admin').text)
        self.c.post('/ui/logout')
        self.assertEqual(self.c.post('/ui/publish').status_code,401)

    def test_admin_model_edit_and_probe(self):
        url=f'http://127.0.0.1:{self.provider.server_port}/v1'
        fields={'name':'Renamed', 'model':'updated', 'url':url}
        path='/ui/models/1'
        self.assertEqual(self.c.put(path,json=fields).status_code,401)
        self.assertEqual(self.c.post(path+'/test').status_code,401)
        self.login(); self.add(1)
        self.assertEqual(self.c.put(path,json=fields).status_code,200)
        self.assertEqual(self.c.post(path+'/test').status_code,200)  # saved key still works
        view=self.c.get('/ui/admin').json()
        self.assertFalse(view['locked'])
        self.assertEqual(view['models'],[{'id':1,'tls_cert':'',**fields}])
        self.assertEqual(self.c.post('/ui/models/999/test').status_code,404)
        self.assertEqual(self.c.put('/ui/models/999',json=fields).status_code,404)
        self.assertEqual(self.c.put(path,json={**fields,'url':url+'/new'}).status_code,422)
        self.add(2)
        self.assertEqual(self.c.put(path,json={**fields,'name':'Model 2'}).status_code,409)
        self.assertEqual(self.c.post('/api/rounds',json={'prompt':'test'}).status_code,201)
        self.assertEqual(self.c.put(path,json={**fields,'model':'replacement'}).status_code,409)
        fields['url'] += '/chat/completions'
        self.assertEqual(self.c.put(path,json={**fields,'key':''}).status_code,200)
        self.assertEqual(self.c.post(path+'/test').status_code,502)
        self.assertEqual(self.c.put(path,json={**fields,'key':'private'}).status_code,200)
        result=self.c.post(path+'/test').json()
        self.assertTrue(result['ok']);self.assertGreaterEqual(result['elapsed_ms'],0)
        with arena.db() as c:
            self.assertEqual(tuple(c.execute('SELECT count(*),count(winner) FROM rounds').fetchone()),(1,0))

    def test_self_signed_https(self):
        cert, key = arena.DATA/'provider.crt', arena.DATA/'provider.key'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
                        '-subj','/CN=localhost','-addext','subjectAltName=DNS:localhost',
                        '-keyout',str(key),'-out',str(cert)], check=True, capture_output=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert,key)
        server = ThreadingHTTPServer(('127.0.0.1',0), Provider)
        server.socket = tls.wrap_socket(server.socket,server_side=True)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        self.login()
        fields = {'name':'Local TLS','model':'local','url':f'https://localhost:{server.server_port}/v1','key':'private'}
        self.assertEqual(self.c.post('/ui/models',json=fields).status_code,201)
        path = '/ui/models/1'
        failed = self.c.post(path+'/test')
        self.assertEqual(failed.status_code,502)
        self.assertIn('Trusted TLS certificate',failed.json()['detail'])
        self.assertEqual(self.c.put(path,json={**fields,'tls_cert':key.read_text()}).status_code,422)
        fields['tls_cert'] = cert.read_text()
        self.assertEqual(self.c.put(path,json=fields).status_code,200)
        self.assertEqual(self.c.post(path+'/test').status_code,200)
        self.assertEqual(self.c.post('/ui/models',json={**fields,'name':'Other','tls_cert':''}).status_code,201)
        self.assertEqual(self.c.post('/ui/models/2/test').status_code,502)  # no shared trust
        self.c.delete('/ui/models/2'); self.add(2)
        self.assertEqual(self.c.post('/api/rounds',json={'prompt':'test'}).status_code,201)
        self.assertEqual(self.c.put(path,json={**fields,'url':fields['url'].replace('localhost','127.0.0.1')}).status_code,200)
        failed = self.c.post(path+'/test')
        self.assertEqual(failed.status_code,502)
        self.assertIn('mismatch',failed.json()['detail'].lower())
        self.assertEqual(self.c.put(path,json={**fields,'tls_cert':''}).status_code,200)
        self.assertEqual(self.c.post(path+'/test').status_code,502)

    def test_comparisons_and_publication(self):
        self.assertEqual(self.c.get('/ui/results-preview').status_code,401)
        self.login()
        self.assertEqual(self.c.get('/ui/results-preview').json()['scores'],[])
        self.assertEqual(self.c.post('/api/rounds',json={'prompt':'test'}).status_code,409)
        self.add(1); self.add(2)
        with self.assertLogs(arena.__name__,level='WARNING') as logs:
            failed = self.c.post('/api/rounds',json={'prompt':'fail'})
        self.assertEqual(failed.status_code,502)
        detail = failed.json()['detail']
        self.assertIn('provider HTTP 400',detail)
        self.assertNotIn('Model 1',detail)
        ref = detail.split()[-1].rstrip('.')
        self.assertTrue(any(ref in line and 'Model 1' in line for line in logs.output))
        self.assertEqual(self.add(3).status_code,201)
        for channel,source,other in [('api','agent','ui'),('ui','human','api')]:
            r=self.c.post(f'/{channel}/rounds',json={'prompt':'test'})
            self.assertEqual(r.status_code,201,r.text)
            d=r.json(); self.assertEqual(len(d['answers']),3)
            self.assertEqual(set(d['answers'][0]),{'choice','text'})
            path=f"/rounds/{d['id']}/vote"; vote={'choice':'A','vote_token':d['vote_token']}
            self.assertEqual(self.c.post('/'+other+path,json=vote).status_code,403)
            self.assertEqual(self.c.post('/'+channel+path,json={**vote,'choice':'Z'}).status_code,422)
            self.assertEqual(self.c.post('/'+channel+path,json=vote).json()['source'],source)
            self.assertEqual(self.c.post('/'+channel+path,json=vote).status_code,409)
            self.assertEqual(self.add(4).status_code,409)
            before=self.c.get('/api/results').json()
            self.assertEqual(sum(s['total'] for s in before['scores']),int(source=='human'))
            preview=self.c.get('/ui/results-preview')
            self.assertEqual(preview.headers['cache-control'],'no-store')
            current=preview.json()['scores']
            self.assertEqual(sum(s['total'] for s in current),1+int(source=='human'))
            self.assertEqual(self.c.get('/api/results').json(),before)
            self.assertEqual(self.c.post('/ui/publish').status_code,200)
            self.assertEqual(self.c.get('/api/results').json()['scores'],current)
        scores=self.c.get('/api/results').json()['scores']
        self.assertEqual([sum(s[k] for s in scores) for k in ('agent','human','total')],[1,1,2])

    def test_shared_single_slot_provider(self):
        self.provider.slot = threading.Lock()
        self.login(); self.add(1); self.add(2)
        for mid in [1,2]:
            self.assertEqual(self.c.post(f'/ui/models/{mid}/test').status_code,200)
        response = self.c.post('/ui/rounds', json={'prompt':'single slot'})
        self.assertEqual(response.status_code,201,response.text)
        self.assertEqual(len(response.json()['answers']),2)

    def test_progress_retry_and_activity(self):
        self.assertEqual(self.c.get('/ui/activity').status_code,401)
        self.login();self.add(1);self.add(2)
        r=self.c.post('/ui/rounds/stream',json={'prompt':'sensitive prompt'})
        events=[json.loads(line) for line in r.text.splitlines()]
        states=[e['states'] for e in events if e['type']=='progress']
        self.assertEqual(states[0],{'A':'queued','B':'queued'})
        self.assertTrue(any('querying' in s.values() for s in states))
        self.assertTrue(any('retrying' in s.values() for s in states))
        self.assertEqual(states[-1],{'A':'answered','B':'answered'})
        result=events[-1]['round'];self.assertEqual([a['text'] for a in result['answers']],['fixture-final-text-7429']*2)
        self.assertEqual(self.c.post(f"/ui/rounds/{result['id']}/vote",json={'vote_token':result['vote_token'],'choice':'A'}).status_code,200)
        for hidden in ['Model 1','Model 2','private thoughts']:
            self.assertNotIn(hidden,r.text)
        logs=self.c.get('/ui/activity').text
        for hidden in ['sensitive prompt','private thoughts','fixture-final-text-7429',result['vote_token'],'Bearer private']:
            self.assertNotIn(hidden,logs)
        self.assertIn('finish=length',logs);self.assertIn('Model 1',logs);self.assertIn('/vote',logs)
        with self.assertLogs(arena.__name__,level='WARNING'):
            failed=self.c.post('/ui/rounds/stream',json={'prompt':'fail'})
        last=json.loads(failed.text.splitlines()[-1]);self.assertEqual(last['type'],'error')
        ref=last['detail'].split()[-1].rstrip('.')
        rows=self.c.get('/ui/activity',params={'errors':True,'ref':ref}).json()['entries']
        self.assertEqual(len(rows),2);self.assertTrue(all('HTTP 400' in r['detail'] for r in rows))

    def test_replay_consent_cache_and_read_only_access(self):
        self.login();self.add(1);self.add(2)
        self.assertIn('id="shareReplay" checked',self.c.get('/').text)
        for extra in [{},{'share_replay':False}]:
            r=self.c.post('/ui/rounds',json={'prompt':'do not store',**extra})
            self.assertEqual(r.status_code,201)
        self.assertEqual(self.c.get('/ui/replay').status_code,404)
        stream=self.c.post('/ui/rounds/stream',json={'prompt':'private stream','share_replay':False})
        self.assertEqual(json.loads(stream.text.splitlines()[-1])['type'],'result')
        with self.assertLogs(arena.__name__,level='WARNING'):
            self.assertEqual(self.c.post('/api/rounds',json={'prompt':'fail'}).status_code,502)
        self.assertEqual(self.c.get('/api/status').json()['cached_prompts'],0)
        stream=self.c.post('/ui/rounds/stream',json={'prompt':'shared comparison','share_replay':True})
        original=json.loads(stream.text.splitlines()[-1])['round']
        self.assertEqual(self.c.get('/ui/replay').status_code,404)  # same browser
        agent=self.c.post('/api/rounds',json={'prompt':'public agent comparison'}).json()
        self.assertEqual(self.c.get('/api/status').json()['cached_prompts'],1)
        item=self.c.get('/ui/replay').json()
        self.assertEqual((item['prompt'],item['source']),('public agent comparison','agent'))
        self.assertNotIn('vote_token',item);self.assertNotIn('id',item)
        self.assertEqual([(a['choice'],a['text']) for a in item['answers']],[(a['choice'],a['text']) for a in agent['answers']])
        self.c.cookies.clear()
        self.assertEqual(self.c.get('/api/status').json()['cached_prompts'],2)
        with patch('arena.secrets.randbelow',return_value=0):
            item=self.c.get('/ui/replay').json()
        self.assertEqual((item['prompt'],item['source']),('shared comparison','human'))
        self.assertEqual(item['answers'],original['answers'])
        with arena.db() as c:
            self.assertEqual(tuple(c.execute('SELECT count(*),count(winner) FROM rounds').fetchone()),(5,0))
            self.assertEqual([r[0] for r in c.execute('SELECT prompt FROM replays ORDER BY id')],['shared comparison','public agent comparison'])

    def test_replay_ballots_are_independent_human_votes(self):
        self.login(); self.add(1); self.add(2)
        agent=self.c.post('/api/rounds',json={'prompt':'cached'}).json()
        live=self.c.post(f"/api/rounds/{agent['id']}/vote",json={'choice':'A','vote_token':agent['vote_token']}).json()
        self.c.post('/ui/publish'); snapshot=self.c.get('/api/results').json()
        item=self.c.get('/ui/replay').json(); self.assertIsNone(item['ballot'])
        path=f"/ui/replay/{item['replay_id']}/vote"
        self.assertEqual(self.c.post(path,json={'choice':'Z'}).status_code,422)
        receipt=self.c.post(path,json={'choice':'B'}).json()
        self.assertEqual(receipt,{'source':'human','winner':live['models']['B'],'models':live['models']})
        self.assertEqual(self.c.post(path,json={'choice':'A'}).status_code,409)
        self.assertEqual(self.c.get('/ui/replay').json()['ballot'],receipt)
        self.assertEqual(self.c.get('/api/results').json(),snapshot)
        scores=self.c.get('/ui/results-preview').json()['scores']
        self.assertEqual({s['name']:(s['human'],s['agent']) for s in scores},
                         {live['models']['A']:(0,1),live['models']['B']:(1,0)})
        self.c.post('/ui/publish');self.assertEqual(self.c.get('/api/results').json()['scores'],scores)
        self.c.cookies.clear();self.assertEqual(self.c.post(path,json={'choice':'A'}).status_code,403)
        self.assertIsNone(self.c.get('/ui/replay').json()['ballot'])
        self.assertEqual(self.c.post(path,json={'choice':'A'}).status_code,200)
        self.c.post('/ui/rounds',json={'prompt':'own','share_replay':True})
        with arena.db() as c:
            own_id=c.execute('SELECT id FROM replays WHERE prompt=?',('own',)).fetchone()[0]
            self.assertEqual(c.execute('SELECT count(*) FROM replay_votes').fetchone()[0],2)
        self.assertEqual(self.c.post(f'/ui/replay/{own_id}/vote',json={'choice':'A'}).status_code,404)

    def test_incomplete_and_malformed_replies(self):
        for raw in [b'not JSON',b'{"choices":[]}',b'{"choices":[{"message":{"content":null},"finish_reason":"content_filter"}]}']:
            with self.assertRaises(arena.CompletionError) as exc:
                arena.visible_answer(raw)
            self.assertFalse(exc.exception.retry)

    def test_qwen_reasoning_only_retry(self):
        self.login();self.add(1);self.add(2)
        with arena.db() as c:
            c.execute("UPDATE models SET model='qwen3.5:9b' WHERE id=1")
        self.provider.requests=[]
        resp=self.c.post('/api/rounds',json={'prompt':'reasoning budget test'})
        self.assertEqual(resp.status_code,201,resp.text)
        self.assertEqual([a['text'] for a in resp.json()['answers']],['Mock answer']*2)
        qwen=[r for r in self.provider.requests if r['model']=='qwen3.5:9b']
        self.assertEqual(len(qwen),2)
        self.assertNotIn('reasoning_effort',qwen[0]);self.assertEqual(qwen[1]['reasoning_effort'],'none')
        self.assertEqual(qwen[1]['max_tokens'],arena.app.state.retry_tokens)
        self.assertEqual(qwen[0]['messages'],qwen[1]['messages'])
        other=[r for r in self.provider.requests if r['model']=='2']
        self.assertEqual(len(other),1);self.assertNotIn('reasoning_effort',other[0])
        self.assertIn('reasoning_effort=none',self.c.get('/ui/activity').text)
