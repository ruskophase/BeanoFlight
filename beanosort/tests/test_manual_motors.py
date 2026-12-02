from beanosort.models import MachineJob,User
from test_machine_jobs import prepared
from test_web import client_for,token


def test_motor_form_auth_explicit_submit_reload_and_job_link(system):
    op=prepared(system)
    with system.db.write() as s:
        job=s.get(MachineJob,op)
        job.state='running'
    client=client_for(system)
    calls=[]
    def machine(endpoint,path,body=None):
        calls.append((path,body))
        if body:return {'state':'acknowledged','outcomes':{'speed_sps':'acknowledged'}}
        return {'available':True,'speed_sps':90,'duty_percent':28,'revision':2}
    client.app.state.machine_jobs.transport.call=machine
    path=f'/jobs/{op}/motors'
    assert f'href="{path}" target="_blank" rel="noopener"' in client.get('/jobs/'+op).text
    page=client.get(path)
    assert page.status_code==200 and 'Update values' in page.text and page.headers['cache-control']=='no-store'
    body=dict(key='one',revision='2',speed_sps='103',duty_percent='27.6')
    assert client.post(path+'/update',data=body).status_code==403
    body['csrf']=token(page)
    assert client.post(path+'/update',data=body|{'client_id':'forged'}).status_code==409
    assert client.post(path+'/update',data=body|{'duty_percent':'inf'}).status_code==409
    assert all(call[1] is None for call in calls)
    response=client.post(path+'/update',data=body,follow_redirects=False)
    assert response.status_code==303 and response.headers['location']==path
    assert 'Controller acknowledged the update' in client.get(path).text
    client.get(path)
    assert [b for _,b in calls if b]==[dict(operator=system.uid,id='one',revision=2,speed_sps=103,duty_percent=27.6)]
    with system.db.write() as s:s.get(User,system.uid).active=False
    assert client.post(path+'/update',data=body,follow_redirects=False).headers['location']=='/login'
    client.close()


def test_motor_controls_unavailable_for_replay_or_disconnected_machine(system):
    client=client_for(system)
    replay=prepared(system,source='recording')
    assert '/motors" target="_blank"' not in client.get('/jobs/'+replay).text
    assert client.get(f'/jobs/{replay}/motors').status_code==409
    op=prepared(system)
    prepared_page=client.get(f'/jobs/{op}/motors')
    assert 'Update values</button>' not in prepared_page.text
    with system.db.write() as s:s.get(MachineJob,op).state='running'
    page=client.get(f'/jobs/{op}/motors')
    assert page.status_code==200 and 'role="alert"' in page.text and 'Update values</button>' not in page.text
    client.close()
