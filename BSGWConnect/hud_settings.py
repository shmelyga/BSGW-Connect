"""Native HUD V2 settings. Existing EDMC keys are retained verbatim."""
import json
import tkinter as tk

PREFERENCES='BSGWConnectHUDV2Preferences'
COLLAPSED='BSGWConnectHUDV2Collapsed'
FONT='BSGWConnectHUDV2Font'

def font_preference(config):
    value=config.get_str(FONT)
    # Migrate only the retired font value. Keep explicit Segoe UI and every other key.
    if value=='lt-gram':
        config.set(FONT,'montserrat')
        return 'montserrat'
    return value if value in ('montserrat','segoe-ui') else 'montserrat'

def preferences(config):
    defaults={'radius':30,'ageHours':168,'carriers':'exclude','pad':'auto','planMode':'stops','cargoCapacity':None,'manualCapacity':False}
    saved_pad=config.get_str('BSGWConnectOverlaypad')
    def result():
        if saved_pad in ('auto','any','M','L'):defaults['pad']=saved_pad
        return defaults
    try:
        raw=json.loads(config.get_str(PREFERENCES) or '{}')
        if not isinstance(raw,dict):return result()
        if type(raw.get('radius')) is int and 10<=raw['radius']<=500:defaults['radius']=raw['radius']
        if raw.get('ageHours') in (1,6,24,72,168,336,720):defaults['ageHours']=raw['ageHours']
        for k,values in [('carriers',('exclude','all','only')),('pad',('auto','any','M','L')),('planMode',('stops','nearest'))]:
            if raw.get(k) in values:defaults[k]=raw[k]
        if type(raw.get('cargoCapacity')) is int and 1<=raw['cargoCapacity']<=100000:defaults['cargoCapacity']=raw['cargoCapacity']
        defaults['manualCapacity']=raw.get('manualCapacity') is True
    except (ValueError,TypeError):pass
    return result()

VIEW='BSGWConnectHUDV2View'

def view_preferences(config):
    try:
        value=json.loads(config.get_str(VIEW) or '{}')
        return value if isinstance(value,dict) else {}
    except (ValueError,TypeError):return {}

def open_settings(parent,owner,hud,config,apply,control):
    # Compatibility entry point: only the single real Connect controller opens.
    return control()
