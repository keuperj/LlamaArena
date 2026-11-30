"""LlamaArena — run as the ordinary Linux account that owns the arena."""
import asyncio
import hashlib
import json
import logging
import os
import pwd
import secrets
import sqlite3
import ssl
import time
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

import httpx
import pam
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from render_answers import render_answers
from arena_tls import private_dir, serve

STATIC = Path(__file__).resolve().parent / 'static'
OWNER = pwd.getpwuid(os.getuid()).pw_name
DATA = Path(os.environ.get('LLAMAARENA_DATA', '~/.local/share/llamaarena')).expanduser()
SCHEMA = '''
CREATE TABLE IF NOT EXISTS models(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, url TEXT NOT NULL, model TEXT NOT NULL, key TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rounds(id TEXT PRIMARY KEY, secret TEXT NOT NULL, source TEXT NOT NULL CHECK(source IN ('human','agent')), choices TEXT NOT NULL, winner INTEGER REFERENCES models(id), voted_at TEXT);
CREATE TABLE IF NOT EXISTS publications(id INTEGER PRIMARY KEY, published_at TEXT DEFAULT CURRENT_TIMESTAMP, scores TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS replays(id INTEGER PRIMARY KEY, round_id TEXT UNIQUE NOT NULL REFERENCES rounds(id), owner TEXT NOT NULL, prompt TEXT NOT NULL, answers TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS replay_votes(replay_id INTEGER NOT NULL REFERENCES replays(id), voter TEXT NOT NULL, winner INTEGER NOT NULL REFERENCES models(id), voted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(replay_id,voter));
CREATE TABLE IF NOT EXISTS activity(id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT DEFAULT CURRENT_TIMESTAMP, source TEXT, event TEXT, ref TEXT, detail TEXT, error INTEGER);
'''

@contextmanager
def db():
    conn = sqlite3.connect(DATA / 'arena.sqlite3')
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()

@asynccontextmanager
async def lifespan(app):
    os.umask(0o077)
    private_dir(DATA)
    with db() as c:
        c.executescript(SCHEMA)
        if 'tls_cert' not in {row['name'] for row in c.execute('PRAGMA table_info(models)')}:
            c.execute("ALTER TABLE models ADD COLUMN tls_cert TEXT NOT NULL DEFAULT ''")
    app.state.busy = 0
    app.state.retry_tokens = int(os.environ.get('LLAMAARENA_RETRY_TOKENS','2048'))
    if not 1 <= app.state.retry_tokens <= 4096:
        raise RuntimeError('LLAMAARENA_RETRY_TOKENS must be between 1 and 4096.')
    app.state.provider_locks = WeakValueDictionary()
    app.state.model_timeout = int(os.environ.get('LLAMAARENA_MODEL_TIMEOUT', '180'))
    if not 1 <= app.state.model_timeout <= 3600:
        raise RuntimeError('LLAMAARENA_MODEL_TIMEOUT must be between 1 and 3600 seconds.')
    app.state.sessions = {}
    app.state.attempts = deque()
    yield

app = FastAPI(title='LlamaArena', lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount('/static', StaticFiles(directory=STATIC), name='static')

def audit(source,event,detail='',ref='',error=False):
    with db() as c:
        cur = c.execute('INSERT INTO activity(source,event,detail,ref,error) VALUES(?,?,?,?,?)',
                        (source,event,detail,ref,int(error)))
        c.execute('DELETE FROM activity WHERE id<=?',(cur.lastrowid-10000,))

@app.middleware('http')
async def request_activity(request, call_next):
    start = time.monotonic()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        # Log route templates, never raw paths, query strings, headers or bodies.
        route = getattr(request.scope.get('route'),'path',None)
        if route and route not in ('/static','/ui/activity'):
            source = 'agent' if route.startswith('/api/') else 'browser'
            audit(source, f'{request.method} {route}',f'HTTP {status} · {round((time.monotonic()-start)*1000)} ms',error=status>=400)

@app.get('/ui/activity', include_in_schema=False)
async def activity(request: Request, before: int=0, errors: bool=False, ref: str=''):
    protected(request)
    with db() as c:
        rows = c.execute('''SELECT * FROM activity WHERE (?=0 OR id<?) AND (?=0 OR error=1)
                          AND (?='' OR ref=?) ORDER BY id DESC LIMIT 101''',(before,before,errors,ref,ref)).fetchall()
    return JSONResponse({'entries':[dict(r) for r in rows[:100]],'older':rows[99]['id'] if len(rows)>100 else None},headers={'Cache-Control':'no-store'})

@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    return JSONResponse({'detail': 'Invalid or missing field. Check the API schema.'}, status_code=422)

def with_footer(html):
    footer = (STATIC / 'footer.html').read_text(encoding='utf-8')
    html = html.replace('</head>', '<link rel="stylesheet" href="/static/footer.css"></head>')
    return HTMLResponse(html.replace('</body>', footer + '</body>'))

@app.get('/docs', include_in_schema=False)
def api_docs():
    swagger = get_swagger_ui_html(openapi_url=app.openapi_url, title='LlamaArena · Agent API',
                                  swagger_favicon_url='/static/logo.svg')
    return with_footer(swagger.body.decode())

@app.get('/', include_in_schema=False)
@app.get('/admin', include_in_schema=False)
@app.get('/results', include_in_schema=False)
def page():
    return with_footer((STATIC / 'index.html').read_text(encoding='utf-8'))

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')

class Login(Strict):
    password: str = Field(min_length=1, max_length=1024)

class Model(Strict):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=256)
    key: str = Field(default='', max_length=4096)
    tls_cert: str = Field(default='', max_length=32768)

class ModelEdit(Model):
    # Missing/null keeps the secret; an explicit empty string clears it.
    key: str | None = Field(default=None, max_length=4096)

class Prompt(Strict):
    prompt: str = Field(min_length=1, max_length=12000)

class BrowserPrompt(Prompt):
    share_replay: bool = Field(default=False, strict=True)

class ReplayChoice(Strict):
    choice: str

class Vote(ReplayChoice):
    vote_token: str = Field(max_length=128)

def web_only(r):
    if r.headers.get('x-arena-ui') != '1' or r.headers.get('sec-fetch-site') == 'cross-site':
        raise HTTPException(403, 'Use the arena website.')

def protected(r):
    web_only(r)
    if app.state.sessions.get(r.cookies.get('arena_session'), 0) <= time.monotonic():
        raise HTTPException(401, 'Sign in with the launching Linux account.')

@app.post('/ui/login', include_in_schema=False)
async def login(body: Login, request: Request, response: Response):
    web_only(request)
    local = request.url.hostname in {'127.0.0.1', 'localhost', '::1'} and request.client.host in {'127.0.0.1', '::1'}
    if not local and request.url.scheme != 'https':
        raise HTTPException(403, 'Admin login requires HTTPS or loopback.')
    now = time.monotonic()
    attempts = app.state.attempts
    while attempts and attempts[0] < now - 60:
        attempts.popleft()
    if len(attempts) >= 5:
        raise HTTPException(429, 'Too many attempts. Try again in one minute.')
    attempts.append(now)
    if '\0' in body.password or not await asyncio.to_thread(pam.pam().authenticate, OWNER, body.password, service='login', resetcreds=False):
        raise HTTPException(401, 'Linux login failed.')
    sessions = app.state.sessions
    for old in list(sessions):
        if sessions[old] <= now:
            del sessions[old]
    token = secrets.token_urlsafe(32)
    sessions[token] = now + 3600
    response.set_cookie('arena_session', token, max_age=3600, httponly=True, secure=request.url.scheme == 'https', samesite='strict', path='/ui')
    return {'owner': OWNER}

@app.post('/ui/logout', include_in_schema=False)
async def logout(request: Request, response: Response):
    web_only(request)
    app.state.sessions.pop(request.cookies.get('arena_session'), None)
    response.delete_cookie('arena_session', path='/ui')
    return {'ok': True}

@app.get('/ui/admin', include_in_schema=False)
async def dashboard(request: Request):
    protected(request)
    with db() as c:
        return {'owner': OWNER, 'models': [dict(m) for m in c.execute('SELECT id,name,model,url,tls_cert FROM models')], 'locked': bool(c.execute('SELECT 1 FROM rounds LIMIT 1').fetchone())}

def editable(c):
    c.execute('BEGIN IMMEDIATE')
    if app.state.busy or c.execute('SELECT 1 FROM rounds LIMIT 1').fetchone():
        raise HTTPException(409, 'Roster is locked for comparison.')

def tls_verify(pem):
    if not pem:
        return True  # Use HTTPX's normal verification settings.
    return ssl.create_default_context(cadata=pem)

def model_settings(body):
    try:
        u = urlsplit(body.url)
        valid = u.hostname and (u.port is None or u.port > 0)
    except ValueError:
        valid = False
    if not valid or u.scheme not in {'http','https'} or u.username is not None or u.query or u.fragment or not body.model.strip() or not body.name.strip():
        raise HTTPException(422, 'Enter a model name, model ID and HTTP(S) base URL without credentials or query parameters.')
    if body.tls_cert:
        if u.scheme != 'https':
            raise HTTPException(422, 'A trusted certificate requires an HTTPS endpoint.')
        try:
            if 'PRIVATE KEY' in body.tls_cert or not body.tls_cert.strip().startswith('-----BEGIN CERTIFICATE-----'):
                raise ValueError
            tls_verify(body.tls_cert)
        except (ValueError, ssl.SSLError, TypeError):
            raise HTTPException(422, 'Paste a public PEM certificate, not a private key or file path.')
    return body.name.strip(), body.url.rstrip('/'), body.model.strip()

@app.post('/ui/models', status_code=201, include_in_schema=False)
async def add(body: Model, request: Request):
    protected(request)
    settings = model_settings(body)
    with db() as c:
        editable(c)
        if c.execute('SELECT count(*) FROM models').fetchone()[0] >= 5:
            raise HTTPException(409, 'Maximum five models.')
        try:
            c.execute('INSERT INTO models(name,url,model,key,tls_cert) VALUES(?,?,?,?,?)',(*settings, body.key, body.tls_cert))
        except sqlite3.IntegrityError:
            raise HTTPException(409, 'Model name already in use.')
    return {'ok': True}

def saved_model(c, mid):
    row = c.execute('SELECT * FROM models WHERE id=?', (mid,)).fetchone()
    if row is None:
        raise HTTPException(404, 'Model not found.')
    return row

@app.put('/ui/models/{mid}', include_in_schema=False)
async def edit_model(mid: int, body: ModelEdit, request: Request):
    protected(request)
    name, url, model = model_settings(body)
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        old = saved_model(c, mid)
        if app.state.busy:
            raise HTTPException(409, 'A comparison is running. Try again after it finishes.')
        if (name, model) != (old['name'], old['model']) and c.execute('SELECT 1 FROM rounds LIMIT 1').fetchone():
            raise HTTPException(409, 'The roster is locked. Only connection settings can change.')
        if url != old['url'] and old['key'] and body.key is None:
            raise HTTPException(422, 'For a changed endpoint, enter its API key or select Remove saved key.')
        try:
            cert = body.tls_cert if 'tls_cert' in body.model_fields_set else old['tls_cert']
            if cert and urlsplit(url).scheme != 'https':
                raise HTTPException(422, 'Clear the trusted certificate before switching to HTTP.')
            c.execute('UPDATE models SET name=?,url=?,model=?,key=COALESCE(?,key),tls_cert=? WHERE id=?',
                      (name, url, model, body.key, cert, mid))
        except sqlite3.IntegrityError:
            raise HTTPException(409, 'Model name already in use.')
    return {'ok': True}

@app.delete('/ui/models/{mid}', include_in_schema=False)
async def remove(mid: int, request: Request):
    protected(request)
    with db() as c:
        editable(c)
        c.execute('DELETE FROM models WHERE id=?',(mid,))
    return {'ok': True}

def replay_owner(request):
    return digest(request.cookies.get('arena_replay',''))

def available(c, owner):
    return c.execute('SELECT count(*) FROM replays WHERE owner != ?', (owner,)).fetchone()[0]

@app.get('/api/status')
def status(request: Request, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    with db() as c:
        return {'models': c.execute('SELECT count(*) FROM models').fetchone()[0], 'capacity': 5,
                'cached_prompts': available(c,replay_owner(request))}

@app.get('/ui/replay', include_in_schema=False)
async def replay(request: Request, response: Response):
    web_only(request)
    owner = browser_owner(request,response)
    response.headers['Cache-Control']='no-store'
    with db() as c:
        c.execute('BEGIN')
        count = available(c,owner)
        if not count:
            raise HTTPException(404,'No shared prompts from other participants are available yet.')
        row = c.execute('''SELECT replays.id,prompt,answers,source,choices FROM replays JOIN rounds ON rounds.id=replays.round_id
                           WHERE owner != ? ORDER BY replays.id LIMIT 1 OFFSET ?''',(owner,secrets.randbelow(count))).fetchone()
        previous = c.execute('SELECT winner FROM replay_votes WHERE replay_id=? AND voter=?',(row['id'],owner)).fetchone()
        ballot = vote_receipt(c,json.loads(row['choices']),previous['winner'],'human') if previous else None
    answers = json.loads(row['answers'])
    await render_answers(answers)
    return {'prompt':row['prompt'],'answers':answers,'source':row['source'],'cached_prompts':count,
            'replay_id':row['id'],'ballot':ballot}

@app.post('/ui/replay/{replay_id}/vote', include_in_schema=False)
def replay_vote(replay_id: int, body: ReplayChoice, request: Request):
    web_only(request)
    if not request.cookies.get('arena_replay'):
        raise HTTPException(403,'Open a replay with browser cookies enabled before voting.')
    voter = replay_owner(request)
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('''SELECT owner,choices FROM replays JOIN rounds ON rounds.id=round_id
                           WHERE replays.id=? AND owner != ?''',(replay_id,voter)).fetchone()
        if not row:
            raise HTTPException(404,'Replay unavailable.')
        choices = json.loads(row['choices'])
        if body.choice not in choices:
            raise HTTPException(422,'Unknown choice.')
        winner = choices[body.choice]
        inserted = c.execute('''INSERT INTO replay_votes(replay_id,voter,winner) VALUES(?,?,?)
                                ON CONFLICT(replay_id,voter) DO NOTHING''',(replay_id,voter,winner))
        if not inserted.rowcount:
            raise HTTPException(409,'This browser already voted on this replay.')
        return vote_receipt(c,choices,winner,'human')

class CompletionError(ValueError):
    def __init__(self, detail, retry=False, reasoning_only=False):
        super().__init__(detail)
        self.retry = retry
        self.reasoning_only = reasoning_only

def visible_answer(raw):
    try:
        choice = json.loads(raw)['choices'][0]
        message = choice['message']
        content = message.get('content')
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise CompletionError('malformed JSON or missing chat choice/message') from exc
    if isinstance(content,list):
        content = ''.join(p['text'] for p in content if isinstance(p,dict) and
                          p.get('type') in ('text','output_text') and isinstance(p.get('text'),str))
    if isinstance(content,str) and content.strip():
        return content
    finish = choice.get('finish_reason')
    if finish not in ('stop','length','content_filter','tool_calls','function_call'):
        finish = 'unspecified'
    thinking = any(message.get(k) for k in ('thinking','reasoning','reasoning_content'))
    detail = f'no visible answer (finish={finish}, reasoning present={bool(thinking)})'
    raise CompletionError(detail,finish=='length' or (thinking and finish in ('stop','unspecified')),reasoning_only=thinking)

async def model_answer(m, text, timeout, notify=lambda state: None):
    url = urlsplit(m['url'])
    origin = (url.scheme, url.hostname, url.port or (443 if url.scheme == 'https' else 80))
    lock = app.state.provider_locks.setdefault(origin, asyncio.Lock())
    async with lock, asyncio.timeout(timeout):
        notify('querying')
        async with httpx.AsyncClient(verify=tls_verify(m['tls_cert']), timeout=timeout, trust_env=False) as client:
            try:
                return await answer(client, m, text)
            except CompletionError as exc:
                if not exc.retry:
                    raise
                options = {'max_tokens':app.state.retry_tokens}
                # Limit this Ollama-compatible recovery option to Qwen3; do not
                # change the user's prompt or require it of unrelated providers.
                if exc.reasoning_only and m['model'].lower().rsplit('/',1)[-1].startswith('qwen3'):
                    options['reasoning_effort'] = 'none'
                settings = ', '.join(f'{k}={v}' for k,v in options.items())
                notify(f'retrying: {exc}; {settings}')
                return await answer(client, m, text, **options)

async def answer(client, m, text, **options):
    url = m['url']
    if not url.endswith('/chat/completions'):
        url += '/chat/completions'
    headers = {'Authorization': 'Bearer '+m['key']} if m['key'] else {}
    async with client.stream('POST', url, headers=headers, json={'model': m['model'], 'messages':[{'role':'user','content':text}], 'stream':False, **options}) as resp:
        resp.raise_for_status()
        raw = bytearray()
        async for chunk in resp.aiter_bytes():
            raw.extend(chunk)
            if len(raw) > 1024*1024:
                raise CompletionError('chat response exceeds 1 MiB')
        return visible_answer(raw)

@app.post('/ui/models/{mid}/test', include_in_schema=False)
async def test_model(mid: int, request: Request):
    protected(request)
    with db() as c:
        model = saved_model(c, mid)
    started = time.monotonic()
    try:
        async with asyncio.timeout(30):
            await model_answer(model, 'Reply with just the word OK.', 30)
    except (TimeoutError, httpx.TimeoutException):
        raise HTTPException(504, 'Model test timed out.')
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f'Provider returned HTTP {exc.response.status_code}. Check the endpoint, model ID and key.')
    except httpx.RequestError as exc:
        cause = exc
        while cause is not None:
            if isinstance(cause, ssl.SSLCertVerificationError):
                detail = f'TLS verification failed: {cause.verify_message}.'
                if cause.verify_code in (18, 19, 20, 21):
                    detail += ' In Edit settings, paste the verified public PEM into Trusted TLS certificate and save.'
                raise HTTPException(502, detail) from exc
            cause = cause.__cause__ or cause.__context__
        raise HTTPException(502, 'Could not contact the provider. Check the endpoint, connection and TLS configuration.')
    except CompletionError as exc:
        raise HTTPException(502, str(exc)) from exc
    except (ValueError, KeyError, IndexError, TypeError, httpx.InvalidURL):
        raise HTTPException(502, 'Invalid endpoint, key encoding or chat completion response.')
    return {'ok': True, 'elapsed_ms': round((time.monotonic() - started) * 1000)}

def round_error(exc):
    # Never log exception text, provider bodies, prompts, keys or endpoint URLs.
    if isinstance(exc, CompletionError):
        return str(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        return f'provider HTTP {exc.response.status_code}'
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return 'model timed out'
    if isinstance(exc, httpx.RequestError):
        return 'provider connection failed (' + type(exc).__name__ + ')'
    if isinstance(exc, (ValueError, TypeError, IndexError, KeyError)):
        return 'invalid or empty chat completion'
    return 'unexpected provider failure'

async def compare(body, source, progress=lambda event: None, *, owner=None):
    if not body.prompt.strip():
        raise HTTPException(422,'Enter a prompt.')
    with db() as c:
        models = list(c.execute('SELECT * FROM models'))
    if len(models) < 2:
        raise HTTPException(409,'The arena needs at least two configured models.')
    if app.state.busy >= 4:
        raise HTTPException(429,'Arena is busy. Try again shortly.')
    app.state.busy += 1
    ref = secrets.token_hex(5)
    try:
        secrets.SystemRandom().shuffle(models)
        timeout = app.state.model_timeout
        audit(source,'round started',f'{len(models)} models · {len(body.prompt)} prompt characters',ref)
        states = {chr(65+i):'queued' for i in range(len(models))}
        def update(label, state):
            states[label] = state
            progress({'type':'progress','states':states.copy()})
        progress({'type':'progress','states':states.copy()})
        async def query(label, model):
            start = time.monotonic()
            def notify(state):
                audit(source,'model request',f'{model["name"]}: {state}',ref)
                update(label, state.split(':')[0])
            try:
                result = await model_answer(model,body.prompt,timeout,notify)
            except Exception as exc:
                audit(source,'model failed',f'{model["name"]}: {round_error(exc)} · {time.monotonic()-start:.1f}s incl. queue',ref,True)
                update(label,'failed')
                raise
            audit(source,'model answered',f'{model["name"]}: {len(result)} characters · {time.monotonic()-start:.1f}s incl. queue',ref)
            update(label,'answered')
            return result
        async with asyncio.timeout(timeout * len(models) + 15):
            replies = await asyncio.gather(*(query(label,m) for label,m in zip(states,models)), return_exceptions=True)
        failures = []
        for m, reply in zip(models, replies):
            if isinstance(reply, BaseException):
                reason = round_error(reply)
                logging.getLogger(__name__).warning('Round %s: model %r (id=%d): %s',ref,m['name'],m['id'],reason)
                failures.append(reason)
        if failures:
            reasons = '; '.join(sorted(set(failures)))
            raise HTTPException(504 if all(r=='model timed out' for r in failures) else 502,
                                f'No round recorded: {reasons}. Server log reference: {ref}.')
        rid, token = secrets.token_urlsafe(18), secrets.token_urlsafe(32)
        choices = {chr(65+i):m['id'] for i,m in enumerate(models)}
        answers = [{'choice':k,'text':v} for k,v in zip(choices,replies)]
        with db() as c:
            c.execute('INSERT INTO rounds(id,secret,source,choices) VALUES(?,?,?,?)',(rid, digest(token), source, json.dumps(choices)))
            if source == 'agent' or owner is not None:
                c.execute('INSERT INTO replays(round_id,owner,prompt,answers) VALUES(?,?,?,?)',
                          (rid,owner or '',body.prompt,json.dumps(answers)))
        audit(source,'round ready',f'{len(models)} answers',ref)
        return {'id':rid, 'vote_token':token,'answers':answers}
    except TimeoutError:
        audit(source,'round deadline','Timed out including queue time',ref,True)
        logging.getLogger(__name__).warning('Round %s exceeded its deadline (including provider queue time)',ref)
        raise HTTPException(504,f'Round timed out waiting for providers. No round recorded. Server log reference: {ref}.')
    finally:
        app.state.busy -= 1

def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()

@app.post('/api/rounds', status_code=201, description='Successful agent prompts and answers are always stored for public replay. Do not submit secrets.')
async def agent_round(body: Prompt):
    return await compare(body,'agent')

@app.post('/ui/rounds', status_code=201, include_in_schema=False)
async def human_round(body: BrowserPrompt, request: Request, response: Response):
    web_only(request)
    return await compare(body,'human',owner=shared_owner(body,request,response))

def shared_owner(body, request, response):
    if not body.share_replay:
        return None
    return browser_owner(request,response)

def browser_owner(request, response):
    token = request.cookies.get('arena_replay') or secrets.token_urlsafe(32)
    response.set_cookie('arena_replay',token,max_age=365*86400,httponly=True,
                        secure=request.url.scheme=='https',samesite='strict')
    return digest(token)

@app.post('/ui/rounds/stream', include_in_schema=False)
async def stream_round(body: BrowserPrompt, request: Request):
    web_only(request)
    async def events():
        queue = asyncio.Queue()
        async def run():
            try:
                result = await compare(body,'human',queue.put_nowait,owner=owner)
                await render_answers(result['answers'])
                queue.put_nowait({'type':'result','round':result})
            except HTTPException as exc:
                queue.put_nowait({'type':'error','detail':exc.detail})
                audit('human','comparison rejected',f'HTTP {exc.status_code}',error=True)
            except Exception:
                audit('human','comparison error','Unexpected server error',error=True)
                queue.put_nowait({'type':'error','detail':'Unexpected comparison error; check the admin activity log.'})
        task = asyncio.create_task(run())
        try:
            while True:
                event = await queue.get()
                yield json.dumps(event)+'\n'
                if event['type'] in ('result','error'):
                    break
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
    response = StreamingResponse(events(),media_type='application/x-ndjson',headers={'Cache-Control':'no-store','X-Accel-Buffering':'no'})
    owner = shared_owner(body,request,response)
    return response

def cast(rid, body, source):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        r = c.execute('SELECT * FROM rounds WHERE id=?',(rid,)).fetchone()
        if not r or r['source'] != source or not secrets.compare_digest(r['secret'],digest(body.vote_token)):
            raise HTTPException(403,'Invalid round or token.')
        if r['winner'] is not None:
            raise HTTPException(409,'This round already has a vote.')
        choices = json.loads(r['choices'])
        if body.choice not in choices:
            raise HTTPException(422,'Unknown choice.')
        c.execute('UPDATE rounds SET winner=?, voted_at=CURRENT_TIMESTAMP WHERE id=?',(choices[body.choice],rid))
        return vote_receipt(c,choices,choices[body.choice],source)

def vote_receipt(c,choices,winner,source):
    names = dict(c.execute('SELECT id,name FROM models'))
    return {'source':source,'winner':names[winner],'models':{k:names[v] for k,v in choices.items()}}

@app.post('/api/rounds/{rid}/vote')
def agent_vote(rid: str, body: Vote):
    return cast(rid,body,'agent')

@app.post('/ui/rounds/{rid}/vote', include_in_schema=False)
def human_vote(rid: str, body: Vote, request: Request):
    web_only(request)
    return cast(rid,body,'human')

def collected_scores(c):
    return [dict(r) for r in c.execute('''WITH ballots AS (
        SELECT winner,source FROM rounds WHERE winner IS NOT NULL
        UNION ALL SELECT winner,'human' FROM replay_votes)
        SELECT name, count(winner) AS total,
        count(CASE WHEN source='human' THEN 1 END) AS human,
        count(CASE WHEN source='agent' THEN 1 END) AS agent
        FROM models LEFT JOIN ballots ON winner=models.id GROUP BY models.id ORDER BY total DESC,name''')]

@app.get('/ui/results-preview', include_in_schema=False)
def results_preview(request: Request):
    protected(request)
    with db() as c:
        return JSONResponse({'scores':collected_scores(c)},headers={'Cache-Control':'no-store'})

@app.post('/ui/publish', include_in_schema=False)
async def publish(request: Request):
    protected(request)
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        scores = collected_scores(c)
        if not any(s['total'] for s in scores):
            raise HTTPException(409,'Collect a vote before publishing.')
        cur = c.execute('INSERT INTO publications(scores) VALUES(?)',(json.dumps(scores),))
        return {'publication':cur.lastrowid}

@app.get('/api/results')
def results():
    with db() as c:
        r = c.execute('SELECT * FROM publications ORDER BY id DESC LIMIT 1').fetchone()
        return {'publication':r['id'], 'published_at':r['published_at']+'Z', 'scores':json.loads(r['scores'])} if r else {'publication':None,'published_at':None,'scores':[]}

if __name__ == '__main__':
    serve(app, DATA)
