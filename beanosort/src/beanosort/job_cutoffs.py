"""Per-job versions of strict numeric rules, plus read-only selection previews."""
from collections import defaultdict
from decimal import Decimal
import math
import re

from sqlalchemy import func, select

from .models import MachineEvent, MachineJob, Output, Version, identity
from .quantities import DomainError
from .sorting_modes import is_machine_recipe, VALVE_RECIPES, SELECT_ALL


RULES = {
    'dark': ('Dark outliers', 'lab_l', 'below', 'L*'),
    'light': ('Select Light Outliers', 'lab_l', 'above', 'L*'),
    'large': ('Large area', 'area_mm2', 'above', 'mm²'),
    'small': ('Small area', 'area_mm2', 'below', 'mm²'),
}
REFERENCE_NAMES = {
    'dark': 'Dark outliers: L* below median minus 2 sigma',
    'large': 'Large area: above median plus 2 sigma',
    'small': 'Small area: below median minus 2 sigma',
}


def choices(versions, machine_enabled, environment):
    base = next((v for v in versions if v.kind == 'recipe' and not v.data.get('job_cutoff')
                 and is_machine_recipe(v.data) and v.data.get("operation_mode") == "all_pass_through"), None)
    if not machine_enabled or not base:
        return []
    return [dict(value=f'live-cutoff:{rule}:{base.id}', title=title, rule=rule, feature=feature, unit=unit, relation=relation,
                 machine=True, mode='live valve sorting') for rule,(title,feature,relation,unit) in RULES.items()]


def threshold(raw, rule):
    if rule not in RULES:
        raise DomainError('Choose a listed cutoff recipe')
    text = str(raw).strip()
    if len(text) > 32 or not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)', text):
        raise DomainError('Enter a non-negative decimal cutoff using a decimal point')
    number = Decimal(text)
    feature = RULES[rule][1]
    if feature == 'lab_l' and number > 100:
        raise DomainError('Lightness must be between 0 and 100 L*')
    if feature == 'area_mm2' and number >= 1000000:
        raise DomainError('Area must be below 1,000,000 mm² in the recorded feature schema')
    formatted = format(number, 'f')
    return formatted.rstrip('0').rstrip('.') if '.' in formatted else formatted


def matches(value, cutoff):
    if value is None:
        return None
    observed, boundary = Decimal(str(value)), Decimal(cutoff['value'])
    return observed < boundary if cutoff['relation'] == 'below' else observed > boundary


def decode_choice(payload):
    choice = payload['recipe_id']
    if choice.startswith('cutoff:'):
        raise DomainError('The preview and simulation options have been replaced. Select a current live cutoff recipe.')
    if choice.startswith('live-cutoff:'):
        parts = choice.split(':')
        if len(parts) != 3 or parts[1] not in RULES:
            raise DomainError('Unknown job cutoff recipe')
        payload.update(recipe_id=parts[2], cutoff_rule=parts[1], live_cutoff=True)


def pinned_data(base, cutoff):
    data = dict(base.data, job_cutoff=cutoff)
    if cutoff.get('execution') == 'live_valves':
        data.update(operation_mode='live_cutoff', feature=cutoff['feature'], relation=cutoff['relation'],
                    decision='First usable calibrated stereo sample; eligible live valve plans only')
    elif not is_machine_recipe(base.data):
        data.update(lower=cutoff['value'], upper=cutoff['value'], comparison='strict',
                    statistics_basis='Operator-entered per-job cutoff; reference statistics describe archived measurements only')
        data.pop('sigma', None)
    return data


def pin(session, user, base, payload):
    from .handling import latest_profile
    from .references import RECIPE_SCHEMA
    from .service import audit

    rule = payload['cutoff_rule']
    value = threshold(payload.get('cutoff_value', ''), rule)
    title, feature, relation, unit = RULES[rule]
    machine = is_machine_recipe(base.data)
    if base.data.get('operation_mode') == SELECT_ALL or base.data.get('job_cutoff') or not (machine or (base.data.get('schema') == RECIPE_SCHEMA
            and base.data.get('feature') == feature and base.data.get('relation') == relation)):
        raise DomainError('Cutoff property and direction must match the selected recipe')
    profile_id = payload.get('cutoff_profile_id') or None
    if profile_id:
        profile = latest_profile(session, payload['portion_id'])
        if not profile or profile.id != profile_id or not evidence_url(session, profile):
            raise DomainError('Source evidence changed. Reload the cutoff preview before preparing this job')
    cutoff = dict(rule=rule, feature=feature, relation=relation, unit=unit, value=value,
                  base_recipe_id=base.id, source_profile_id=profile_id)
    if payload.get('live_cutoff'):
        if not machine or (payload.get('machine') or {}).get('request',{}).get('source')!='live':
            raise DomainError('Live cutoff recipes require the live sorter and live cameras')
        cutoff['execution']='live_valves'
    symbol = '<' if relation == 'below' else '>'
    name = f'{title} · {symbol} {value} {unit}' + (' · live valves' if payload.get('live_cutoff') else ' · valves-off preview' if machine else '')
    version = (session.scalar(select(func.max(Version.version)).filter_by(kind='recipe', name=name)) or 0) + 1
    result = Version(id=identity('version'), kind='recipe', name=name, version=version,
                     operator_id=user.id, data=pinned_data(base, cutoff))
    session.add(result)
    session.flush()
    audit(session, user, 'job_cutoff_pinned', {'version_id':result.id, **cutoff})
    return result


def evidence_url(session, profile):
    from .measurement_charts import profile_url
    if not profile:
        return None
    machine_url = profile_url(session, profile)
    if machine_url:
        return machine_url
    if profile.data.get('retained_population'):
        return f'/portions/{profile.portion_id}/populations?profile_id={profile.id}'
    stream = profile.data.get('logical_stream') or profile.stream
    if (profile.data.get('reference_population') and not profile.data.get('material_population_unknown')
            and stream in {'selected', 'pass_through'}):
        return profile.data.get('population_analysis_url') or f'/jobs/{profile.operation_id}/populations?population={stream}'
    return None


def source_preview(session, portion_id, rule, raw):
    from .handling import latest_profile
    from .measurement_charts import context, profile_url
    from .machine_photos import reference
    from .retained_populations import build_population, members
    from .models import Portion
    from .service import get

    get(session, Portion, portion_id)
    if rule not in RULES:
        raise DomainError('Unknown cutoff rule')
    title, feature, relation, unit = RULES[rule]
    boundary = threshold(raw, rule) if raw != '' else None
    cutoff = {'value':boundary, 'relation':relation}
    profile = latest_profile(session, portion_id)
    url = evidence_url(session, profile)
    if not url:
        return {'available':False}
    photos = []
    rows = []
    warnings = []
    if profile_url(session, profile):
        ctx = context(session, profile.operation_id, profile.id, include_histograms=False)
        selective = ctx['machine_job'].request.get('recipe') in VALVE_RECIPES
        if selective:
            p = Decimal(session.get(Version,ctx['operation'].capture_model_id).data['probability'])
            stream = profile.data.get('logical_stream') or profile.data.get('applies_to') or profile.stream
            warnings.append('Output membership is estimated from reported actions and assumed capture probability.')
            if profile.data.get('destination_combination'):
                warnings.append('Only the latest sorting contribution is represented.')
        scoped = ctx['rows'] if selective else [r for r in ctx['rows'] if r['id'] in ctx['scope_ids']['pass_through']]
        candidates = defaultdict(list)
        for r in scoped:
            v = r['features'].get(feature)
            weight = 1
            if selective:
                weight = (p if stream=='selected' else 1-p) if r['targeted'] else int(stream=='pass_through' and r['passed'])
                if not weight:continue
            rows.append((v, weight))
            if boundary is not None and matches(v, cutoff):
                candidates[r['operation_id']].append(r['bean_sequence'])
        for op, seqs in candidates.items():
            origin = session.get(MachineJob, op)
            if origin.request.get('image_mode') != 'stereo' or origin.state not in {'completed','failed'}:
                continue
            wanted = set(seqs)
            crops = select(MachineEvent.sequence, MachineEvent.data).where(
                MachineEvent.operation_id == op, MachineEvent.data['kind'].as_string() == 'images'
            ).order_by(MachineEvent.sequence)
            for sequence, event in session.execute(crops.execution_options(yield_per=100)):
                ref = reference(event)
                if ref and ref['bean_sequence'] in wanted:
                    photos.append(f"/jobs/{op}/measurements/photos/{sequence}/{ref['cameras'][0]}")
                    wanted.remove(ref['bean_sequence'])
                if not wanted or len(photos) == 6:
                    break
            if len(photos) == 6:
                break
        sources = {item['job'].request['source'] for item in ctx['evidence_sources']}
        basis = ('live tracked observations' if sources == {'live'} else 'replayed tracked observations'
                 if 'live' not in sources else 'live and replayed tracked observations')
        if selective:basis='expected output count from tracked observations'
        warnings.append('Physical population coverage is unknown.')
        if ctx['mixed_configuration']:
            warnings.append('Contributions use different machine settings, sources or calibrations.')
        if ctx['evidence_limitations']:
            warnings.append('Some earlier contents lack scoped observations.')
    else:
        population = profile.data.get('retained_population')
        if not population:
            # Older sorting outputs retain run membership and an immutable output mass.
            output = session.scalar(select(Output).filter_by(operation_id=profile.operation_id, portion_id=portion_id))
            if output is None:
                return {'available':False}
            population = build_population(session, portion_id, profile.data, output.mass_mg, original=profile)
        for item in members(session, population):
            v, weight = item['features'].get(feature), item['count']
            rows.append((v, weight))
            if boundary is not None and matches(v, cutoff) and len(photos) < 6:
                bean = item['bean']
                camera = next((c for c in ('CamL','CamR') if bean.get('photo_'+c)), None)
                if camera:
                    photos.append(f"/reference-datasets/{item['dataset'].id}/photos/{bean['bean_sequence']}/{camera}")
        basis = 'estimated beans, weighted by retained simulated membership'
    known = [(v, w) for v,w in rows if v is not None]
    unknown = sum(w for v,w in rows if v is None)
    matched = sum(w for v,w in known if boundary is not None and matches(v, cutoff))
    bins = []
    if known:
        step = 1 if feature == 'lab_l' else 2
        low = math.floor(min(v for v,_ in known)/step)*step
        high = max(v for v,_ in known)
        width = max(step, math.ceil((high-low+step)/(48*step))*step)
        counts = [0]*(math.floor((high-low)/width)+1)
        for v,w in known:
            counts[math.floor((v-low)/width)] += w
        bins = [dict(lo=low+i*width, hi=low+(i+1)*width, count=float(n)) for i,n in enumerate(counts)]
    return dict(available=True, profile_id=profile.id, url=url, basis=basis, warnings=warnings,
                known=float(sum(w for _,w in known)), unknown=float(unknown), matched=float(matched),
                bins=bins, photos=photos)


def timing_preview(session, operation_id, cutoff):
    """One finalized track per denominator. Evaluate the first usable timely sample separately."""
    from .machine_jobs import measured_features
    first_timely = {}
    final = {}
    feature = cutoff['feature']
    events = select(MachineEvent.data).where(MachineEvent.operation_id == operation_id,
        MachineEvent.data['kind'].as_string().in_(['measurement','bean'])).order_by(MachineEvent.sequence)
    for event in session.scalars(events.execution_options(yield_per=200)):
        row = event['data']
        seq = row['bean_sequence']
        if event['kind'] == 'bean':
            final[seq] = matches(measured_features(row['features'])[feature], cutoff)
        elif row.get('available_before_deadline') is True and seq not in first_timely:
            value = measured_features(row)[feature]
            if value is not None:
                first_timely[seq] = matches(value, cutoff)
    return dict(finalized=len(final), matched=sum(v is True for v in final.values()),
                missing=sum(v is None for v in final.values()), timely=len(final.keys() & first_timely.keys()),
                timely_matched=sum(first_timely.get(seq) is True for seq in final),
                matched_both=sum(match is True and first_timely.get(seq) is True for seq,match in final.items()))
