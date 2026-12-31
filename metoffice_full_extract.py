"""
Newhaven Met Office seven-day forecast extractor.

Extracts:
- Daily maximum and minimum temperatures
- Weather conditions
- Tide times and heights above Chart Datum
- Highest and lowest wave heights
- Maximum wind gusts
- Feels-like temperatures
- Rain probability
- Humidity
- UV
- Visibility
- Sunrise and sunset
- Air pollution

Diagnostic extraction.
Incomplete forecasts are not approved for publication.
"""

import asyncio
import json
import re
import sys

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.async_api import async_playwright


# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

BASE = "https://weather.metoffice.gov.uk/forecast/u100chk9u"

OUTPUT = Path("forecast_candidate.json")

TIMEZONE = ZoneInfo("Europe/London")

HEADINGS = [
    "Tides",
    "Sea",
    "Wind",
    "Feels like",
    "Next rain",
    "Humidity",
    "UV",
    "Visibility",
    "Sunrise and sunset",
    "Air pollution"
]


# --------------------------------------------------
# GENERAL HELPERS
# --------------------------------------------------

def number(text, label, unit=""):

    pattern = (
        re.escape(label)
        + r"\s*(-?\d+(?:\.\d+)?)\s*"
        + re.escape(unit)
    )

    match = re.search(pattern, text, re.I)

    return float(match.group(1)) if match else None


def date_header(text, day):

    date = datetime.fromisoformat(day)

    label = (
        date.strftime("%A")
        + " "
        + str(date.day)
        + " "
        + date.strftime("%B")
    )

    if date.date() == datetime.now(TIMEZONE).date():
        label = "Today"

    pattern = (
        r"(?im)^\s*"
        + re.escape(label)
        + r"\s*\n\s*\|\s*\n\s*"
        + r"Newhaven\s*-\s*West Quay"
    )

    return re.search(pattern, text)


# --------------------------------------------------
# SEVEN-DAY TEMPERATURE OVERVIEW
# --------------------------------------------------

def extract_temperature_overview(text, dates):
    """
    Extract maximum and minimum temperatures from
    the seven-day overview near the top of the page.

    Expected tile sequence:
        Today
        Fri 1
        Sat 2
        ...

    Each tile contains two temperatures:
        Maximum
        Minimum

    The parser checks the complete sequence before
    accepting any temperatures.
    """

    overview = text.split("Hourly forecast", 1)[0]

    lines = [
        line.strip()
        for line in overview.splitlines()
        if line.strip()
    ]

    # Temperature values such as 8°, -2°, 10°C.
    temperature_pattern = re.compile(
        r"^(-?\d+(?:\.\d+)?)\s*°\s*C?$",
        re.I
    )

    expected_labels = []

    for index, day in enumerate(dates):

        date = datetime.fromisoformat(day)

        if index == 0:
            label = "Today"
        else:
            label = (
                date.strftime("%a")
                + " "
                + str(date.day)
            )

        expected_labels.append(label.lower())

    # Find all possible daily tile headings.
    candidates = []

    for index, line in enumerate(lines):

        if line.lower() in expected_labels:
            candidates.append(index)

    # Search for seven consecutive date tiles.
    for start in candidates:

        results = {}
        position = start
        successful = True

        for day, expected in zip(
            dates,
            expected_labels
        ):

            # Find the next expected date heading.
            heading_index = None

            for i in range(
                position,
                min(position + 15, len(lines))
            ):

                if lines[i].lower() == expected:
                    heading_index = i
                    break

            if heading_index is None:
                successful = False
                break

            # Find the next tile heading.
            next_heading = len(lines)

            for i in range(
                heading_index + 1,
                min(heading_index + 15, len(lines))
            ):

                if lines[i].lower() in expected_labels:
                    next_heading = i
                    break

            section = lines[
                heading_index + 1:next_heading
            ]

            temperatures = []

            for line in section:

                match = temperature_pattern.fullmatch(
                    line
                )

                if match:
                    temperatures.append(
                        float(match.group(1))
                    )

            if len(temperatures) < 2:
                successful = False
                break

            maximum = temperatures[0]
            minimum = temperatures[1]

            # Basic plausibility validation.
            if maximum < minimum:
                successful = False
                break

            results[day] = {
                "max": maximum,
                "min": minimum
            }

            position = next_heading

        if successful and len(results) == len(dates):
            return results

    raise ValueError(
        "Could not validate all seven maximum/minimum "
        "temperature pairs from the overview. "
        "Overview excerpt: "
        + repr(lines[:120])
    )


# --------------------------------------------------
# DAILY WEATHER DESCRIPTION
# --------------------------------------------------

def weather(text, day):
    """
    Extract the displayed weather description.

    Today uses NEXT HOUR.
    Future dates use the daily heading.

    The description is not restricted to a fixed
    list of weather phrases.
    """

    weekday = datetime.fromisoformat(
        day
    ).strftime("%A")

    lines = [
        line.strip()
        for line in text.split(
            "Hourly forecast", 1
        )[0].splitlines()
        if line.strip()
    ]

    today = (
        day == datetime.now(
            TIMEZONE
        ).date().isoformat()
    )

    anchors = (
        ["NEXT HOUR"]
        if today
        else [weekday]
    )

    for i, line in enumerate(lines):

        if line.casefold() not in [
            a.casefold() for a in anchors
        ]:
            continue

        section = lines[i + 1:i + 9]

        for j, entry in enumerate(section):

            match = re.fullmatch(
                r"(-?\d+(?:\.\d+)?)\s*°\s*C?",
                entry
            )

            if not match:
                continue

            for candidate in section[j + 1:j + 5]:

                if re.search(
                    r"(?i)"
                    r"degrees? celsius|"
                    r"maximum|minimum|temperature|"
                    r"feels like|gust|"
                    r"\d+\s*%|^\d+°",
                    candidate
                ):
                    continue

                if re.fullmatch(
                    r"[A-Za-z][A-Za-z ,/\-]{1,90}",
                    candidate
                ):

                    return {
                        "day": weekday,
                        "temperature_c": float(
                            match.group(1)
                        ),
                        "condition": candidate,
                        "basis": (
                            "next_hour"
                            if today
                            else "daily_hero"
                        )
                    }

    return {
        "day": weekday,
        "temperature_c": None,
        "condition": None,
        "diagnostic_hero_tail": lines[-100:]
    }


# --------------------------------------------------
# DATE-SPECIFIC DAILY PANELS
# --------------------------------------------------

def parse(text, day):

    header = date_header(text, day)

    if not header:
        raise ValueError(
            "Requested date header missing"
        )

    block = text[header.end():]

    stop = re.search(
        r"(?m)^\s*"
        r"(?:Forecast filters $$\d+$$|"
        r"Time and weather)\s*$",
        block
    )

    if stop:
        block = block[:stop.start()]

    panels = {}

    for i, name in enumerate(HEADINGS):

        match = re.search(
            r"(?m)^\s*"
            + re.escape(name)
            + r"\s*$",
            block
        )

        if not match:
            panels[name] = ""
            continue

        end = len(block)

        for later in HEADINGS[i + 1:]:

            next_match = re.search(
                r"(?m)^\s*"
                + re.escape(later)
                + r"\s*$",
                block[match.end():]
            )

            if next_match:
                end = min(
                    end,
                    match.end()
                    + next_match.start()
                )

        panels[name] = block[
            match.end():end
        ].strip()

    # ----------------------------------------------
    # TIDES
    # ----------------------------------------------

    tides = [
        {
            "type": kind.lower(),
            "time": time.replace(" ", ""),
            "height_m_cd": float(height)
        }

        for kind, time, height in re.findall(
            r"\b(HIGH|LOW) TIDE\s+"
            r"(\d{1,2}:\d{2}\s*[ap]m)\s+"
            r"(\d+(?:\.\d+)?)\s*metres",
            panels["Tides"],
            re.I
        )
    ]

    # ----------------------------------------------
    # RAIN PROBABILITY
    # ----------------------------------------------

    rain = panels["Next rain"]

    chance = number(
        rain,
        "CHANCE OF RAIN",
        "%"
    )

    if chance is None:

        match = re.search(
            r"(?i)\b"
            r"(?:rain|showers|drizzle|snow|sleet)"
            r"\s*(<\s*\d+|\d+(?:\.\d+)?)\s*%",
            rain
        )

        if match:

            value = match.group(1).replace(
                " ", ""
            )

            if value.startswith("<"):
                chance = {
                    "less_than_percent": float(
                        value[1:]
                    )
                }
            else:
                chance = float(value)

    # ----------------------------------------------
    # SUNRISE AND SUNSET
    # ----------------------------------------------

    times = re.findall(
        r"\b\d{2}:\d{2}\b",
        panels["Sunrise and sunset"]
    )

    updated = re.search(
        r"Updated:\s*([^\n]+)",
        text
    )

    # ----------------------------------------------
    # RESULT
    # ----------------------------------------------

    result = {

        "date": day,

        "url": f"{BASE}#?date={day}",

        "verified_date_header":
            header.group(0).strip(),

        "daily_weather":
            weather(text[:header.start()], day),

        "updated_text":
            updated.group(1)
            if updated
            else None,

        "tides": tides,

        "wave_high_m": number(
            panels["Sea"],
            "HIGHEST WAVE",
            "m"
        ),

        "wave_low_m": number(
            panels["Sea"],
            "LOWEST WAVE",
            "m"
        ),

        "wind_gust_max_mph": number(
            panels["Wind"],
            "DAILY HIGHEST GUST",
            "mph"
        ),

        "feels_like_c": {
            "high": number(
                panels["Feels like"],
                "DAILY HIGH",
                "°C"
            ),
            "low": number(
                panels["Feels like"],
                "DAILY LOW",
                "°C"
            )
        },

        "rain_chance_percent": chance,

        "humidity_percent": {
            "high": number(
                panels["Humidity"],
                "DAILY HIGH",
                "%"
            ),
            "low": number(
                panels["Humidity"],
                "DAILY LOW",
                "%"
            )
        },

        "sunrise":
            times[0]
            if times
            else None,

        "sunset":
            times[1]
            if len(times) > 1
            else None,

        "panels_raw": panels
    }

    # ----------------------------------------------
    # VALIDATION
    # ----------------------------------------------

    errors = []

    if len(tides) < 3:
        errors.append("Missing tides")

    if (
        result["wave_high_m"] is None
        or result["wave_low_m"] is None
    ):
        errors.append("Missing waves")

    if result["wind_gust_max_mph"] is None:
        errors.append("Missing gust")

    if result["daily_weather"]["condition"] is None:
        errors.append("Missing weather hero")

    result["validation_errors"] = errors

    return result


# --------------------------------------------------
# MAIN EXTRACTION
# --------------------------------------------------

async def main():

    today = datetime.now(
        TIMEZONE
    ).date()

    dates = [
        (
            today + timedelta(days=i)
        ).isoformat()
        for i in range(7)
    ]

    days = []

    temperature_overview = None

    async with async_playwright() as p:

        browser = await p.chromium.launch(
            headless=True
        )

        context = await browser.new_context(
            locale="en-GB",
            timezone_id="Europe/London",
            viewport={
                "width": 1440,
                "height": 1000
            }
        )

        for day in dates:

            url = f"{BASE}#?date={day}"

            page = await context.new_page()

            try:

                await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=60000
                )

                # Wait until the requested date appears.
                for attempt in range(45):

                    text = await page.locator(
                        "body"
                    ).inner_text()

                    header = date_header(
                        text,
                        day
                    )

                    if (
                        header
                        and re.search(
                            r"(?m)^\s*Tides\s*$",
                            text[header.end():]
                        )
                        and re.search(
                            r"(?m)^\s*Sea\s*$",
                            text[header.end():]
                        )
                    ):
                        break

                    await page.wait_for_timeout(
                        1000
                    )

                else:
                    raise TimeoutError(
                        "Requested date never appeared "
                        "in summary"
                    )

                await page.wait_for_timeout(
                    1000
                )

                text = await page.locator(
                    "body"
                ).inner_text()

                # ----------------------------------
                # EXTRACT WEEKLY TEMPERATURES ONCE
                # ----------------------------------

                if temperature_overview is None:

                    temperature_overview = (
                        extract_temperature_overview(
                            text,
                            dates
                        )
                    )

                    print(
                        "Seven-day temperatures:",
                        temperature_overview,
                        flush=True
                    )

                # ----------------------------------
                # EXTRACT SELECTED DAY
                # ----------------------------------

                item = parse(
                    text,
                    day
                )

                # Add actual daily maximum/minimum
                # from the seven-day overview.

                temperatures = (
                    temperature_overview[day]
                )

                item["temperature_max_c"] = (
                    temperatures["max"]
                )

                item["temperature_min_c"] = (
                    temperatures["min"]
                )

            except Exception as error:

                item = {
                    "date": day,
                    "url": url,
                    "validation_errors": [
                        f"{type(error).__name__}: "
                        f"{error}"
                    ]
                }

            print(
                day,
                item["validation_errors"],
                flush=True
            )

            days.append(item)

            await page.close()

        await browser.close()

    # --------------------------------------------------
    # FINAL VALIDATION
    # --------------------------------------------------

    for item in days:

        if item.get("validation_errors"):
            continue

        if item.get("temperature_max_c") is None:
            item["validation_errors"].append(
                "Missing maximum temperature"
            )

        if item.get("temperature_min_c") is None:
            item["validation_errors"].append(
                "Missing minimum temperature"
            )

    complete = (
        len(days) == 7
        and all(
            not item["validation_errors"]
            for item in days
        )
    )

    report = {

        "purpose":
            "Diagnostic candidate, not published forecast",

        "generated_utc":
            datetime.now(
                ZoneInfo("UTC")
            ).isoformat(),

        "source": BASE,

        "days": days,

        "complete_daily_summaries": complete
    }

    OUTPUT.write_text(
        json.dumps(
            report,
            indent=2,
            ensure_ascii=False
        ),
        encoding="utf-8"
    )

    print(
        "Complete daily summaries:",
        complete,
        flush=True
    )

    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(
        asyncio.run(main())
    )
