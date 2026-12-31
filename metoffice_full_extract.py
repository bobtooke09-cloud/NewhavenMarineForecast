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

def get_daily_weather(text, day):
    """Read the large day / temperature / condition hero, not weekly tiles."""
    weekday=datetime.fromisoformat(day).strftime('%A')
    prefix=text.split('Hourly forecast',1)[0]
    pattern=(r'(?im)^\s*'+re.escape(weekday)+r'\s*$\s*'
             r'(-?\d+(?:\.\d+)?)\s*°\s*C?\s*\n\s*'
             r'([^\n]{2,65})')
    m=re.search(pattern,prefix)
    if not m:
        return {'day':weekday,'temperature_c':None,'condition':None}
    return {'day':weekday,'temperature_c':float(m.group(1)),
            'condition':m.group(2).strip()}

def rain_probability(text):
    explicit=number_after(text,'CHANCE OF RAIN','%')
    if explicit is not None: return explicit
    m=re.search(r'(?i)\b(?:rain|showers|drizzle|snow|sleet)\s*(<\s*\d+|\d+(?:\.\d+)?)\s*%',text)
    if m:
        value=m.group(1).replace(' ','')
        return {'less_than_percent':float(value[1:])} if value.startswith('<') else float(value)
    return None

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
        'date': day, 'url': f'{BASE}#?date={day}', 'daily_weather': heading,
        'updated_text': updated, 'tides': tides,
        'wave_high_m': number_after(sea, 'HIGHEST WAVE', 'm'),
        'wave_low_m': number_after(sea, 'LOWEST WAVE', 'm'),
        'wind_gust_max_mph': number_after(wind, 'DAILY HIGHEST GUST', 'mph'),
        'feels_like_c': highlow(feels, '°C'),
        'rain_chance_percent': rain_probability(rain),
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
    if heading['temperature_c'] is None or heading['condition'] is None: errors.append('Missing daily weather heading')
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
                # Locate the daily summary by its Tides/Sea/Wind sequence,
                # not by a brittle date-heading string (which varies in the UI).
                match=re.search(r'(?m)^\s*Tides\s*$', text)
                if not match:
                    raise ValueError('Daily Tides panel not found; body excerpt: '+repr(text[-1800:]))
                start=match.start()
                block=text[start:]
                # The detailed forecast starts at a second section; only parse
                # the first occurrence of each named daily summary panel.
                detail=re.search(r'(?m)^\s*(?:Forecast filters \(\d+\)|Time and weather)\s*$',block)
                if detail: block=block[:detail.start()]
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
                weather_heading=get_daily_weather(text[:start],day)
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
