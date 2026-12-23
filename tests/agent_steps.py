"""Exercise the real plan/approve protocol against the isolated test workspaces."""

def approve_drafts(client, reply, **runtime):
    assert reply['caseCreation']['run'] is None
    path = '/api/agent/tasks/' + reply['taskId']
    task = client.get(path).json()
    assert task['state'] == 'draft' and not task['runId']
    response = client.post(path + '/plan', json={'version': 0, 'environmentId': 'test'})
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan['state'] == 'ready' and not plan['runId']
    assert len(plan['plan']['cases']) == reply['caseCreation']['draftCount']
    response = client.post(path + '/approve', json={'version': plan['version'], **runtime})
    assert response.status_code == 200, response.text
    return response.json()['run']
