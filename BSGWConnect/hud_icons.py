"""Shared, verified category/building aliases. Unknown means ?, never Coriolis."""
import json
from pathlib import Path
import re
DATA=json.loads(Path(__file__).with_name('icon-map.json').read_text('utf-8'))
def normalized(value):return re.sub('[^a-z0-9]','',str(value or '').lower())
def station_icon(value):
    key=normalized(value)
    return next((r['asset'] for r in DATA['rules'] if re.search(r['pattern'],key)),None)
def building_icon(value):
    identifier=DATA['building_names'].get(str(value or '').strip().lower(),value)
    return next((asset for name,asset in DATA['building_icons'].items() if normalized(name)==normalized(identifier)),None)
