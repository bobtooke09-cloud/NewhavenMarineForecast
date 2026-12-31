"""Diagnostic Met Office daily-summary extractor for Newhaven.
Run with Playwright Chromium. Never publishes an incomplete forecast.
"""
import asyncio
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from playwright.async_api import async_playwright

BASE = 'https://weather.metoffice.gov.uk/forecast/u100chk9u'
HEADINGS = ['Tides', 'Sea', 'Wind', 'Feels like', 'Next rain', 'Humidity', 'UV', 'Visibility', 'Sunrise and sunset', 'Air pollution']
OUTPUT = Path('forecast_candidate.json')

def parse_panel(text):
    text = re.sub(r'\n{3,}', '\n\n', text.strip())
    return text

def tide_events(text):
    matches = re.findall(r'\b(HIGH|LOW) TIDE\s+(\d{1,2}:\d{2}\s*[ap]m)\s+(\d+(?:\.\d+)?)\s*metres', text, re.I)
    return [{'type': kind.lower(), 'time': time.replace(' ', ''), 'height_m_cd': float(height)} for kind, time, height in matches]

def number_after(text, label, unit=''):
    match = re.search(re.escape(label) + r'\s*(-?\d+(?:\.\d+)?)\s*' + re.escape(unit), text, re.I)
    return float(match.group(1)) if match else None

def parse(day, panels, heading, updated):
    tides = tide_events(panels.get('Tides', ''))
    sea = panels.get('Sea', '')
    wind = panels.get('Wind', '')
    feels = panels.get('Feels like', '')
    rain = panels.get('Next rain', '')
    humidity = panels.get('Humidity', '')
    visibility = panels.get('Visibility', '')
    def highlow(text, unit):
        return {'high': number_after(text, 'DAILY HIGH', unit), 'low': number_after(text, 'DAILY LOW', unit)}
    sunrise = re.findall(r'\b\d{2}:\d{2}\b', panels.get('Sunrise and sunset', ''))
    result = {
        'date': day, 'url': f'{BASE}#?date={day}', 'daily_heading': heading,
        'updated_text': updated, 'tides': tides,
        'wave_high_m': number_after(sea, 'HIGHEST WAVE', 'm'),
        'wave_low_m': number_after(sea, 'LOWEST WAVE', 'm'),
        'wind_gust_max_mph': number_after(wind, 'DAILY HIGHEST GUST', 'mph'),
        'feels_like_c': highlow(feels, '°C'),
        'rain_chance_percent': number_after(rain, 'CHANCE OF RAIN', '%'),
        'humidity_percent': highlow(humidity, '%'),
        'uv': parse_panel(panels.get('UV', '')),
        'visibility': parse_panel(visibility),
        'sunrise': sunrise[0] if len(sunrise)>0 else None,
        'sunset': sunrise[1] if len(sunrise)>1 else None,
        'air_pollution': parse_panel(panels.get('Air pollution', '')),
        'panels_raw': panels,
    }
    errors=[]
    if len(tides) < 3: errors.append('Fewer than 3 tide events')
    if result['wave_high_m'] is None or result['wave_low_m'] is None: errors.append('Missing wave range')
    if result['wind_gust_max_mph'] is None: errors.append('Missing wind gust')
    result['validation_errors']=errors
    return result

async def main():
    today=datetime.now(ZoneInfo('Europe/London')).date()
    days=[]
    async with async_playwright() as p:
        browser=await p.chromium.launch(headless=True)
        context=await browser.new_context(locale='en-GB', timezone_id='Europe/London', viewport={'width':1440,'height':1000})
        for offset in range(7):
            day=(today+timedelta(days=offset)).isoformat()
            page=await context.new_page()
            url=f'{BASE}#?date={day}'
            print('Opening', url, flush=True)
            try:
                await page.goto(url, wait_until='domcontentloaded', timeout=60000)
                # The site contains hidden duplicate headings. Do not wait on .first visibility.
                # Poll for actual populated daily-summary panel content.
                await page.wait_for_function('''() => {
                    const s = document.body.innerText;
                    return /HIGH TIDE[\\s\\S]{0,100}metres/i.test(s) && /HIGHEST WAVE[\\s\\S]{0,50}m/i.test(s);
                }''', timeout=30000)
                await page.wait_for_timeout(1800)
                # Use visible DOM text only, bounded by the date-specific summary header.
                text=await page.locator('body').inner_text()
                selected=datetime.fromisoformat(day).strftime('%a %-d %b')
                header_matches=list(re.finditer(re.escape(selected)+r'\s*\|\s*Newhaven\s*-\s*West Quay', text, re.I))
                if not header_matches:
                    raise ValueError(f'Selected daily-summary header {selected!r} not found')
                # The first matching date-specific header precedes the daily summary cards.
                start=header_matches[0].end()
                block=text[start:]
                # Stop at the end of summary; detailed forecast has another date header.
                next_header=re.search(re.escape(selected)+r'\s*\|\s*Newhaven\s*-\s*West Quay', block, re.I)
                if next_header: block=block[:next_header.start()]
                panels={}
                for i,name in enumerate(HEADINGS):
                    # Exact heading on its own line, avoiding inline mentions.
                    match=re.search(r'(?m)^\s*'+re.escape(name)+r'\s*$',block)
                    if not match:
                        panels[name]=''
                        continue
                    end=len(block)
                    for later in HEADINGS[i+1:]:
                        m=re.search(r'(?m)^\s*'+re.escape(later)+r'\s*$',block[match.end():])
                        if m: end=min(end,match.end()+m.start())
                    panels[name]=parse_panel(block[match.end():end])
                updated_match=re.search(r'Updated:\s*([^\n]+)', text)
                # Heading at top of page, not the repeating weekly strip.
                top=text[:start]
                weather_heading=top[-500:]
                item=parse(day,panels,weather_heading,updated_match.group(1) if updated_match else None)
                print(day, 'tides',len(item['tides']), 'waves',item['wave_low_m'],item['wave_high_m'], 'errors',item['validation_errors'],flush=True)
            except Exception as exc:
                item={'date':day,'url':url,'validation_errors':[f'{type(exc).__name__}: {exc}']}
                print('FAILED',day,item['validation_errors'],flush=True)
            days.append(item)
            await page.close()
        await browser.close()
    report={'purpose':'Diagnostic candidate; not published forecast','generated_utc':datetime.now(ZoneInfo('UTC')).isoformat(), 'source':BASE, 'days':days}
    report['complete_daily_summaries']=len(days)==7 and all(not x['validation_errors'] for x in days)
    OUTPUT.write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')
    print('Wrote',OUTPUT,'complete:',report['complete_daily_summaries'])
    return 0 if report['complete_daily_summaries'] else 1

if __name__=='__main__':
    sys.exit(asyncio.run(main()))
