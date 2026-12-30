from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select

from beanosort import job_cutoffs
from beanosort.models import MachineJob, Operation, Particle, Station, Version
from beanosort.quantities import DomainError, kg
from beanosort.references import create_recipe, matches
from beanosort.service import prepared_snapshot
from test_machine_jobs import integration, prepared
from test_measurement_charts import events, finished
from test_references import reference
from test_web import client_for, token


@pytest.mark.parametrize(('rule','field','direction','boundary'), [
    ('dark','lab_l','below','26'), ('light','lab_l','above','26'), ('large','area_mm2','above','52'), ('small','area_mm2','below','52'),
])
def test_prepare_and_execute_cutoff(system, tmp_path, rule, field, direction, boundary):
    x = system
    did, rid, _ = reference(x, tmp_path)
    if rule != 'dark':
        name = 'Fixture lightness above median' if rule == 'light' else job_cutoffs.REFERENCE_NAMES[rule]
        rid = create_recipe(x.db,x.uid,'fixture-reference-'+rule,name,did,field,direction)
    with x.db.read() as s:
        original = deepcopy(s.get(Version,rid).data)
    pid, *_ = x.receive('1')
    existing, data = x.prepare(pid,'1')
    x.workflow.delete_prepared_sorting(x.uid,'discard-initial-fixture',existing,confirm_unstarted=True)
    client = client_for(x)
    choice = f'cutoff:{rule}:{rid}'
    assert choice not in client.get('/recipes').text
    page = client.get('/jobs/new')
    assert client.get('/jobs/new',params={'recipe_id':choice}).status_code == 409
    assert client.post('/jobs',data=dict(data,recipe_id=choice,key='stale-browser-cutoff',
                       csrf=token(page),ready='on',cutoff_value=boundary)).status_code == 409
    # Archived simulated jobs can still run with their original semantics.
    op=x.workflow.prepare(x.uid,'archived-simulated-job',dict(data,recipe_id=rid,cutoff_rule=rule,cutoff_value=boundary))
    with x.db.read() as s:
        pinned = s.get(Operation,op).recipe_id
        recipe = s.get(Version,pinned).data
        assert recipe['job_cutoff'] == dict(value=boundary,unit='L*' if field=='lab_l' else 'mm²',feature=field,
                                            relation=direction,rule=rule,base_recipe_id=rid,source_profile_id=None)
        assert s.get(Version,rid).data == original
        assert matches(None,recipe) is None
        assert not matches(boundary,recipe)
    assert 'Operator-entered cutoff' in client.get('/recipes/'+pinned).text
    edit = client.get('/jobs/'+op+'/edit')
    assert edit.status_code==200
    run = x.workflow.start(x.uid,op,count=75,seed='cutoff-selection')
    x.workflow.simulate_next(x.uid,run)
    with x.db.read() as s:
        decisions = []
        for passage in s.scalars(select(Particle).filter_by(run_id=run)):
            value = passage.payload['features'][field]
            decision = passage.payload['decision'] == 'selected'
            assert decision == (value < int(boundary) if direction=='below' else value > int(boundary))
            decisions.append(decision)
        assert any(decisions) and not all(decisions)
    assert client.get('/jobs/'+op+'/populations').status_code == 200
    client.close()


@pytest.mark.parametrize(('raw','rule'),[('','dark'),('NaN','large'),('1e2','small'),('-1','large'),
                                         ('100.0001','dark'),('100.0001','light'),('-0.1','light'),('','light'),('1000000','small')])
def test_invalid_cutoff(raw,rule):
    with pytest.raises(DomainError):
        job_cutoffs.threshold(raw,rule)


def test_source_preview_and_invalid_evidence(system):
    x = system
    _,client,pid,_,url = finished(x,image_mode='stereo',extra_events=[{
        'sequence':4,'kind':'images','created_at':'2026-11-18T08:01:00+00:00','data':{
            'bean_sequence':100,'frame_index':1,'paths':['stereo/100/00000001-CamL.png']}}])
    path = '/portions/'+pid+'/cutoff-preview'
    dark = client.get(path,params={'rule':'dark','value':'30'}).json()
    assert (dark['known'],dark['matched'],dark['unknown']) == (2,1,1)
    assert dark['url'] == url and len(dark['photos']) == 1
    for boundary, expected in [('0',2),('22',1),('29.99',1),('30',0),('100',0)]:
        light = client.get(path,params={'rule':'light','value':boundary}).json()
        assert (light['known'],light['matched'],light['unknown']) == (2,expected,1)
    for rule in ('large','small'):
        area = client.get(path,params={'rule':rule,'value':'30'}).json()
        assert (area['known'],area['matched'],area['unknown']) == (1,0,2)
        assert area['photos'] == []
    client.close()


def test_live_cutoff_edit_replay_and_deadlines(system):
    x = system
    old = prepared(x)
    with x.db.read() as s:
        op = s.get(Operation,old)
        job = s.get(MachineJob,old)
        base = op.recipe_id
        args = dict(prepared_snapshot(s,op), planned_mass=kg(op.planned_mg), ready=True,
                    station_id=s.scalar(select(Station.id).filter_by(kind='machine')),
                    machine=dict(remote_id=str(uuid4()),endpoint=job.endpoint, request=job.request))
    x.workflow.delete_prepared_sorting(x.uid,'remove-preview-fixture',old,confirm_unstarted=True)
    args.update(cutoff_rule='dark',cutoff_value='21')
    with pytest.raises(DomainError,match='Source evidence changed'):
        x.workflow.prepare(x.uid,'wrong-source-profile',dict(args,cutoff_profile_id='another-portion-profile'))
    original = x.workflow.prepare(x.uid,'valid-preview-job',args)
    client = client_for(x)
    path = '/jobs/'+original+'/change-preview-cutoff'
    form = dict(csrf=token(client.get('/jobs/'+original)),key='correct-preview-before-start',cutoff_value='25.00')
    result = client.post(path,data=form)
    assert result.status_code == 200 and 'View matched and timely tracks' in result.text
    updated = result.url.path.split('/')[-1]
    assert updated != original
    assert client.post(path,data=form).url == result.url
    with x.db.read() as s:
        job = s.get(MachineJob,updated)
        cutoff = job.request['selection_preview']
        assert cutoff['value']=='25' and cutoff['base_recipe_id']==base
        assert s.get(MachineJob,original).request['selection_preview']['value']=='21'
        assert s.get(MachineJob,original).state == 'cancelled'
    adapter = integration(x)
    adapter.enqueue(x.uid,updated,'start-for-timing','start')
    assert client.post('/jobs/'+updated+'/change-preview-cutoff',data=dict(form,key='attempt-after-start')).status_code == 409
    adapter.tick()
    numerical = [
        (100, False, 21), (100, True, 25), (100, True, 22),
        (101, True, None), (101, True, 23), (102, False, 21),
    ]
    rows = [{'sequence':i+1,'kind':'measurement','created_at':'2026-11-18T08:00:00+00:00',
             'data':{'bean_sequence':bean,'available_before_deadline':on_time,'caml_lab_l_mean':v}}
            for i,(bean,on_time,v) in enumerate(numerical)]
    adapter.transport.events = rows + [dict(e,sequence=len(rows)+e['sequence']) for e in events()]
    adapter.tick()
    assert all('selection_preview' not in body for _,body in adapter.transport.calls if body)
    result = client.get('/jobs/'+updated+'/cutoff-results')
    assert result.status_code == 200 and '3 finalized' in result.text and '0 also matched on the first' in result.text
    with x.db.read() as s:
        assert job_cutoffs.timing_preview(s,updated,cutoff) == dict(finalized=3,matched=1,missing=1,timely=2,timely_matched=1,matched_both=0)
        assert set(p.payload['decision'] for p in s.scalars(select(Particle))) == {'pass'}
    client.close()


def test_released_simulated_stock_can_inform_a_new_cutoff(system,tmp_path):
    from test_resorting import first_pass
    from beanosort.service import balance

    x = system
    _,base,_,_,_,outputs = first_pass(x,tmp_path)
    pid = outputs['pass_through']
    with x.db.read() as s:
        preview = job_cutoffs.source_preview(s,pid,'dark','100')
        amount = kg(balance(s,pid))
    assert preview['available'] and preview['matched'] == preview['known'] > 0
    assert preview['photos'] and 'estimated' in preview['basis']
    existing,data = x.prepare(pid,amount)
    x.workflow.delete_prepared_sorting(x.uid,'release-resort-fixture',existing,confirm_unstarted=True)
    data.update(recipe_id=base,cutoff_rule='dark',cutoff_value='100',cutoff_profile_id=preview['profile_id'])
    op = x.workflow.prepare(x.uid,'pin-followup-with-evidence',data)
    replacement = x.workflow.edit_prepared_sorting(x.uid,'change-second-pass-cutoff',op,
                                                   dict(data,cutoff_value='25.25'),confirm_unstarted=True)
    with x.db.read() as s:
        original = s.get(Version,s.get(Operation,op).recipe_id).data['job_cutoff']
        changed = s.get(Version,s.get(Operation,replacement).recipe_id).data['job_cutoff']
        assert original['value'] == '100' and changed['value'] == '25.25'
        assert original['source_profile_id'] == changed['source_profile_id'] == preview['profile_id']
    run = x.workflow.start(x.uid,replacement,count=40,seed='second-pass')
    x.workflow.simulate_next(x.uid,run)
    assert x.workflow.simulate_next(x.uid,run,replay_first=True) == 0


@pytest.mark.parametrize('rule', ['dark','light','large','small','select_all'])
def test_live_choices_route_to_two_weighed_outputs(system,monkeypatch,rule):
    from beanosort.machine_jobs import Integration,install_recipe
    from beanosort.weighing import weighing_context
    from beanosort.models import Output,Profile
    from beanosort.measurement_charts import profile_url

    x=system
    base=install_recipe(x.db)
    monkeypatch.setattr(Integration,'enabled',property(lambda self:True))
    catalog={'settings':[{'id':'a'*64,'name':'Test','values':{'name':'Test','conveyor':{'speed_steps_per_second':20},
             'vibration_motor':{'duty_percent':38},'cameras':{'frame_rate_hz':59.5}}}],
             'recipes':['all_pass_through','live_cutoff_v1'],'sources':[{'id':'live','physical':True,'name':'Live cameras'}],
             'maximum_duration_seconds':1800,'maximum_pause_seconds':60,'machine_id':'fake'}
    monkeypatch.setattr(Integration,'catalog',lambda self:catalog)
    pid,*_=x.receive('1')
    initial,data=x.prepare(pid,'1')
    x.workflow.delete_prepared_sorting(x.uid,'release-test-input',initial,confirm_unstarted=True)
    client=client_for(x);choice=f'live-cutoff:{rule}:{base}'
    if rule=='select_all':
        assert install_recipe(x.db) == base
        with x.db.read() as s:
            choice=s.scalars(select(Version.id).filter_by(kind='recipe',name='Select All · nozzle tuning')).one()
        assert choice in client.get('/recipes').text
        assert 'Target every confirmed track' in client.get('/recipes/'+choice).text
    page=client.get('/jobs/new',params={'recipe_id':choice})
    assert page.text.count('data-cutoff-rule=')==4 and choice in page.text
    if rule == 'light':
        assert 'Select Light Outliers' in page.text
        assert 'Lightness above cutoff (L*)' in client.get('/recipes').text
    with x.db.read() as s:station=s.scalar(select(Station.id).filter_by(kind='machine'))
    form=dict(data,recipe_id=choice,csrf=token(page),key='new-physical-cutoff',station_id=station,
              cutoff_value='30',ready='on',machine_settings='a'*64,duration_seconds='60',machine_source='live')
    if rule=='select_all':
        del form['cutoff_value']
        assert client.post('/jobs',data=form).status_code==409   # Old machine service.
        catalog['recipes'].append('select_all_v1')
    for invalid in ({'machine_source':'replay'},{'selected_id':''},{'pass_through_id':data['selected_id']}):
        assert client.post('/jobs',data={**form,**invalid}).status_code==409
    response=client.post('/jobs',data=form)
    assert response.status_code==200,response.text
    op=response.url.path.split('/')[-1]
    if rule=='select_all':
        assert 'Every confirmed track is targeted' in response.text and 'change-live-cutoff' not in response.text
    else:
        corrected=client.post('/jobs/'+op+'/change-live-cutoff',data=dict(csrf=token(response),key='correct-live-value',cutoff_value='31'))
        assert corrected.status_code==200,corrected.text
        op=corrected.url.path.split('/')[-1]
    adapter=integration(x)
    adapter.transport.valve_ready=False
    with pytest.raises(DomainError,match='still prepared'):adapter.enqueue(x.uid,op,'start-live-cutoff','start')
    with x.db.read() as s:assert s.get(MachineJob,op).state=='prepared' and s.get(Operation,op).status=='prepared'
    adapter.transport.valve_ready=True
    adapter.enqueue(x.uid,op,'start-live-cutoff','start');adapter.tick()
    request=next(body for path,body in adapter.transport.calls if body and 'recipe' in body)
    if rule=='select_all':
        assert request['recipe']=='select_all_v1' and 'cutoff' not in request
    else:assert request['recipe']=='live_cutoff_v1' and request['cutoff']['value']=='31' and request['cutoff']['rule']==rule
    if rule == 'light':
        assert (request['cutoff']['feature'], request['cutoff']['relation'], request['cutoff']['unit']) == ('lab_l','above','L*')
    raw=events()
    with x.db.read() as s:remote=s.get(MachineJob,op).remote_id
    prefix='select-all' if rule=='select_all' else 'cutoff'
    raw[0]['data'].update(decision='selected',action='attempted',gate_cycle={
        'success':True,'source':'esp32-s2-gptimer','decision_id':f"{prefix}:{remote}:{raw[0]['data']['bean_sequence']}"})
    raw[1]['data'].update(decision='selected' if rule=='select_all' else 'pass',action='not_issued')
    raw[2]['data'].update(decision='selected',action='unknown')
    adapter.transport.events=raw;adapter.transport.state='completed';adapter.tick()
    with x.db.read() as s:
        ctx=weighing_context(s,s.get(Operation,op),x.db.environment)
        assert {r['stream'] for r in ctx['rows']}=={'selected','pass_through','remainder'}
        rows=list(s.scalars(select(Particle)))
        assert all(p.simulated_destination is None for p in rows)
        assert [p.payload['action'] for p in sorted(rows,key=lambda p:p.source_sequence)]==['attempted','not_issued','unknown']
    page=client.get('/jobs/'+op+'/weigh')
    form={}
    for r in ctx['rows']:
        stream=r['stream']
        form.update({'gross_'+stream:{'selected':'0.600','pass_through':'1.400','remainder':'0.500'}[stream],
                     'weighed_'+stream:'on','revision_'+stream:str(r['container'].revision)})
    page=client.post('/jobs/'+op+'/weigh/review',data=dict(form,csrf=token(page),key=token(page,'key')))
    assert page.status_code==200,page.text
    page=client.post('/jobs/'+op+'/weigh/accept',data=dict(csrf=token(page),review_token=token(page,'review_token'),
                     accept_review='on',reason='Fake device test'))
    assert page.status_code==200,page.text
    with x.db.read() as s:
        outputs=list(s.scalars(select(Output).where(Output.operation_id==op)))
        assert {o.stream:o.mass_mg for o in outputs}=={'selected':100000,'pass_through':900000}
        for o in outputs:
            profile=s.scalar(select(Profile).filter_by(portion_id=o.portion_id))
            assert client.get(profile_url(s,profile)).status_code==200
    client.close()
