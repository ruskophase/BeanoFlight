"""GET-only browser check against a supplied evidence URL; no machine commands.

QA_URL, QA_EVIDENCE_PATH and QA_PASSWORD select an existing/read-only preview.
"""
import json
import math
import os
import re
from pathlib import Path
from urllib.parse import parse_qs,urlsplit
from playwright.sync_api import sync_playwright,expect


def check_scale_on_toggle(page):
    chart = page.locator('[data-population-chart=lab_l]')
    chart.locator('path').first.wait_for()
    report = json.loads(page.locator('#population-data').text_content())
    basis = page.locator('[data-population-basis]').input_value()
    scale = page.locator('[data-population-scale]')
    tooltip = page.locator('[data-chart-tooltip]')
    for toggle in page.locator('[data-population-toggle]').all():
        toggle.set_checked(toggle.get_attribute('data-population-toggle') == 'input')
    check = page.locator('[data-population-toggle=pass_through]')
    titles = {key: page.locator('[data-inspector-population] option[value='+key+']').inner_text()
              for key in ('input', 'pass_through')}
    pop = report['populations'][basis+'_pass_through']
    hist = list(map(float, pop['histograms']['lab_l']))
    bucket = max(range(len(hist)), key=hist.__getitem__)
    assert hist[bucket] > 0
    chart.focus()
    chart.press('ArrowLeft')
    for _ in range(bucket):
        chart.press('ArrowRight')

    # Keep the pointer away from the chart. Its last interval should update
    # even if the operator only touches the scale and legend afterwards.
    for mode in ('count', 'percent'):
        scale.select_option(mode)
        check.press('Space')
        expect(check).to_be_checked()
        ticks = chart.locator('text[text-anchor=end]').all_text_contents()
        assert all(t.endswith('%') == (mode == 'percent') for t in ticks)
        top_value = float(ticks[-1].rstrip('%').replace(',', ''))
        grid = chart.locator('line').all()
        bottom, top = (float(grid[i].get_attribute('y1')) for i in (0, 4))
        label = scale.locator('option:checked').inner_text()
        expect(chart.get_by_text(label, exact=True)).to_have_count(1)
        for key in ('input', 'pass_through'):
            data = report['populations']['input'] if key == 'input' else pop
            values = list(map(float, data['histograms']['lab_l']))
            if mode == 'percent':
                values = [100*v/float(data['count']) for v in values]
            path = chart.locator('path[data-population-series='+key+']').get_attribute('d')
            heights = re.findall(r'[ML][^, ]+,([^ ]+)', path)[::2]
            assert len(heights) == len(values)
            for height, value in zip(heights, values):
                plotted = (bottom-float(height))/(bottom-top)*top_value
                assert math.isclose(plotted, value, abs_tol=0.00051), (mode, key, plotted, value)
            formatted = page.evaluate('v=>v.toLocaleString(undefined,{maximumFractionDigits:3})', values[bucket])
            expect(tooltip).to_contain_text(titles[key]+' '+formatted+('%' if mode == 'percent' else ''))
        expect(tooltip).to_contain_text(label)
        check.press('Space')
        expect(check).not_to_be_checked()
        expect(tooltip).not_to_contain_text(titles['pass_through'])


def main():
    root=Path(__file__).resolve().parents[1];out=Path(os.environ.get('QA_CHART_ARTIFACTS',root/'var/qa/enlarged-charts'));out.mkdir(parents=True,exist_ok=True)
    url=os.environ['QA_URL'];path=os.environ['QA_EVIDENCE_PATH'];requests=[];errors=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True);page=browser.new_page(viewport={'width':1440,'height':1050})
        page.on('pageerror',lambda e:errors.append(str(e)));page.on('request',lambda r:requests.append((r.method,r.url)))
        page.goto(url+'/login');page.get_by_label('Username',exact=True).fill(os.environ.get('QA_USERNAME','admin'))
        page.get_by_label('Password',exact=True).fill(os.environ['QA_PASSWORD']);page.get_by_role('button',name='Sign in',exact=True).click()
        page.goto(url+path);page.wait_for_selector('[data-population-chart] path')
        original_url=page.url;original=json.loads(page.locator('#population-data').text_content())
        original_charts=page.locator('[data-population-chart]').count();feature='lab_l'
        focused_url=page.locator('[data-chart-link=lab_l]').evaluate('a=>a.href')
        for t in page.locator('[data-population-toggle]').all():
            t.set_checked(t.get_attribute('data-population-toggle')=='pass_through')
        page.locator('[data-population-scale]').select_option('count')
        basis=page.locator('[data-population-basis]').input_value()
        pop=original['populations'][basis+'_pass_through']
        edges=original['definitions'][feature]['edges'];value=float(os.environ.get('QA_FEATURE_VALUE','17.5'))
        bucket=next(i for i,(a,b) in enumerate(zip(edges,edges[1:])) if a<=value<b)
        chart=page.locator('[data-population-chart=lab_l]');chart.focus()
        for _ in range(bucket):chart.press('ArrowRight')
        with page.expect_response(lambda r:'/inspect?' in r.url and r.request.resource_type=='fetch') as response:chart.press('Enter')
        inspected=response.value.json();assert inspected['items']
        page.wait_for_function("document.querySelector('[data-population-inspector]').getAttribute('aria-busy')==='false'")
        original_width=chart.bounding_box()['width'];original_inspector=page.locator('[data-population-inspector]').bounding_box()['width']
        link=page.locator('[data-chart-link=lab_l]');assert 'view_bucket='+str(bucket) in link.get_attribute('href')
        link.click();page.wait_for_selector('main.population-focus-page')
        expect(page.locator('[data-population-chart]')).to_have_count(1)
        assert page.locator('[data-population-chart]').get_attribute('data-population-chart')=='lab_l'
        expect(page.locator('[data-population-scale]')).to_have_value('count')
        expect(page.locator('[data-population-toggle=input]')).not_to_be_checked()
        page.wait_for_function("document.querySelector('[data-population-inspector]').getAttribute('aria-busy')==='false'")
        assert json.loads(page.locator('#population-data').text_content())==original
        expect(page.locator('.inspection-beans article').first).to_be_visible()
        assert page.locator('.bean-colour-swatch').count()>0
        page.wait_for_function("[...document.querySelectorAll('.inspection-beans img')].some(i=>i.complete&&i.naturalWidth>0)")
        chart=page.locator('[data-population-chart=lab_l]')
        assert chart.bounding_box()['width']>original_width*1.5
        assert page.locator('[data-population-inspector]').bounding_box()['width']>original_inspector
        widths=[]
        for width,height in ((1440,1050),(1920,1080),(768,1024),(390,844)):
            page.set_viewport_size({'width':width,'height':height});page.wait_for_timeout(150)
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'),width
            chart.focus()
            with page.expect_response(lambda r:'/inspect?' in r.url and r.request.resource_type=='fetch') as selected:chart.press('Enter')
            assert selected.value.json()['matching_count']==inspected['matching_count']
            page.wait_for_function("document.querySelector('[data-population-inspector]').getAttribute('aria-busy')==='false'")
            plot=page.locator('.population-charts').bounding_box();photos=page.locator('[data-population-inspector]').bounding_box()
            available=page.locator('[data-population-explorer]').bounding_box()['width']
            assert abs(plot['width']-available)<2 and abs(photos['width']-available)<2
            assert photos['y']>=plot['y']+plot['height'], 'Photos must be beneath the full-width chart'
            assert page.locator('[data-population-explorer]').evaluate("e=>e.firstElementChild.classList.contains('population-charts')")
            if width>=1440 and page.locator('.inspection-beans article').count()>1:
                cards=page.locator('.inspection-beans article');a=cards.nth(0).bounding_box();b=cards.nth(1).bounding_box()
                assert abs(a['y']-b['y'])<2 and b['x']>a['x'], 'Desktop photos should use a row of cards'
            widths.append({'viewport':width,'chart_width':round(chart.bounding_box()['width']),
                'chart_height':round(chart.bounding_box()['height']),'photos_below_chart':True,'full_width':True})
            page.screenshot(path=str(out/f'chart-{width}.png'),full_page=True)
        page.set_viewport_size({'width':1440,'height':1050})
        page.get_by_role('button',name='Clear bean inspection',exact=True).click()
        expect(page.locator('[data-population-inspector]')).to_be_visible()
        expect(page.locator('.inspection-beans article')).to_have_count(0)
        chart.focus();chart.press('Enter')
        page.wait_for_function("document.querySelector('[data-population-inspector]').getAttribute('aria-busy')==='false'")
        page.get_by_role('link',name='← Back to population evidence',exact=True).click()
        expect(page.locator('[data-population-chart]')).to_have_count(original_charts)
        expect(page.locator('main.population-focus-page')).to_have_count(0)
        assert 'chart' not in parse_qs(urlsplit(page.url).query)
        for key,values in parse_qs(urlsplit(original_url).query).items():assert parse_qs(urlsplit(page.url).query)[key]==values
        expect(page.locator('[data-population-scale]')).to_have_value('count')
        expect(page.locator('[data-population-toggle=input]')).not_to_be_checked()
        page.wait_for_function("document.querySelector('[data-population-inspector]').getAttribute('aria-busy')==='false'")
        assert json.loads(page.locator('#population-data').text_content())==original
        for target in (original_url, focused_url):
            page.goto(target)
            check_scale_on_toggle(page)
        assert not errors,errors
        assert [(m,u) for m,u in requests if m!='GET']==[('POST',url+'/login')]
        browser.close()
    (out/'browser-result.json').write_text(json.dumps({'passed':True,'charts_on_overview':original_charts,'focused_charts':1,
        'same_report_and_evidence_scope':True,'photos_and_colours_loaded':True,'view_choices_and_interval_restored_on_return':True,
        'sizes':widths,'javascript_errors':errors,'operational_posts':0,'hardware_commands':0},indent=2)+'\n')
    print('Enlarged-chart browser checks passed (login and GET requests only)')


if __name__=='__main__':main()
