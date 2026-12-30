"""A job-scoped form. Reading it only reads cached settings from the Jetson."""
from fastapi import Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool
from .auth import require_role
from .models import MachineJob, Operation
from .quantities import DomainError
from .service import get


def register_routes(app, db, machine, user_for, render, form):
    def context(request, key):
        user = user_for(request)
        require_role(user, 'operator', 'supervisor', 'admin')
        with db.read() as s:
            job = get(s, MachineJob, key)
            if job.request.get('source') != 'live':
                raise DomainError('Feed motor controls require a live sorting job.')
        return user, job

    def page(request, key, user, job, result=None):
        error = None
        if job.state == 'prepared':
            snapshot = {'available': False}
        else:
            try:
                snapshot = machine.transport.call(job.endpoint, f'/v1/jobs/{job.remote_id}/motors')
            except DomainError as exc:
                snapshot = {'available': False}
                error = str(exc)
        with db.read() as s:
            response = render(request, 'manual_motors.html', user=user, db_session=s,
                              op=get(s, Operation, key), job=job, motors=snapshot, error=error, result=result)
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/jobs/{key}/motors')
    def motor_page(request: Request, key: str):
        user, job = context(request, key)
        flash = request.session.get('motor_update')
        result = None
        if flash and flash['job'] == key:
            result = request.session.pop('motor_update')['result']
        return page(request, key, user, job, result)

    @app.post('/jobs/{key}/motors/speaker')
    async def speaker_update(request: Request, key: str):
        user, job = context(request, key)
        data = await form(request)
        try:
            profile = dict(method='speaker-peak-v2', **{field:float(data[field]) for field in
                           ('frequency_hz','duty_percent','interval_s')})
            body = dict(id=data['key'], operator=user.id, revision=int(data['revision']),
                        run_id=data['run_id'], speaker_settings=profile)
        except (KeyError, TypeError, ValueError, OverflowError):
            raise DomainError('Enter the speaker frequency, drive and interval.') from None
        return await submit(request, key, job, body)

    async def submit(request, key, job, body):
        try:
            result = await run_in_threadpool(machine.transport.call, job.endpoint, f'/v1/jobs/{job.remote_id}/motors', body)
        except DomainError as exc:
            result = {'state': 'unconfirmed', 'message': str(exc)}
        request.session['motor_update'] = {'job': key, 'result': result}
        return RedirectResponse(f'/jobs/{key}/motors', status_code=303)

    @app.post('/jobs/{key}/motors/update')
    async def update(request: Request, key: str):
        user, job = context(request, key)
        data = await form(request)
        if set(data) != {'csrf', 'key', 'revision', 'speed_sps', 'duty_percent'}:
            raise DomainError('Invalid feed motor form.')
        try:
            duty = float(data['duty_percent'])
            speed = int(data['speed_sps'])
            revision = int(data['revision'])
        except (ValueError, TypeError, OverflowError):
            raise DomainError('Enter a conveyor speed and a vibration PWM percentage.') from None
        speaker = job.request.get('speaker_settings') or job.request.get('settings', {}).get('vibration_speaker', {})
        if not 10 <= speed <= 5000 or not 0 <= duty <= 100 or (round(duty, 2 if speaker else 1) != duty):
            raise DomainError('Use 10–5000 whole steps/s and 0–100% PWM in steps of 0.1%.')
        if revision < 0 or not isinstance(data['key'], str) or not 1 <= len(data['key']) <= 160:
            raise DomainError('Invalid feed motor update identity.')
        body = dict(id=data['key'], operator=user.id, revision=revision, speed_sps=speed, duty_percent=duty)
        return await submit(request, key, job, body)
