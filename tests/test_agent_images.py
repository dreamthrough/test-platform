import json
import httpx
import pytest
from fastapi.testclient import TestClient
from backend import ai_connection, main

IMAGE = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'LOCAL_DIR', tmp_path)
    monkeypatch.setattr(main, 'DB_PATH', tmp_path / 'test.sqlite3')
    main.init_db()
    return TestClient(main.app)


def test_picture_transport(client, monkeypatch):
    data = {'name':'sample.png', 'image':IMAGE}
    sent = []
    def reply(self, url, **kwargs):
        sent.append(kwargs['json']['messages'][0]['content'])
        return httpx.Response(200, json={'choices':[{'message':{'content':json.dumps({'type':'reply','text':'已读图片'})}}]})
    monkeypatch.setattr(ai_connection.httpx.Client, 'post', reply)
    result = client.request('POST','/api/ai/chat',json={'goal':'解释截图','attachment':data,
        'llm':{'mode':'api','baseUrl':'https://test.example','model':'vision','apiKey':'fixture'}})
    assert result.status_code == 200, result.text
    assert sent[0][1] == {'type':'image_url','image_url':{'url':IMAGE}}
    assert IMAGE not in sent[0][0]['text'] and IMAGE not in result.text


def test_image_input(client):
    assert client.post('/api/ai/image-text',json={'image':'https://example.com/demo.png'}).status_code == 400
    assert client.post('/api/ai/image-text',json={'image':IMAGE}, headers={'sec-fetch-site':'cross-site'}).status_code == 403
    assert client.post('/api/ai/chat',json={'goal':'查看截图','attachment':{'name':'s.png','image':IMAGE},
        'llm':{'mode':'subscription','agent':'codex'}}).status_code == 400
