"""D7: explicit opt-in candidate metadata; no network, uploads or registry mutation."""
from types import MappingProxyType
from pathlib import Path
import hashlib

# Do not alias boost to trend_up or tag/wing to unrelated keys.
EMOJI_KEYS=MappingProxyType({'coin':'coin','rep':'rep','heart':'heart','sparkle':'sparkle','flower':'flower','invite':'invite','boost':None,'tag':None,'wing':None})
ART_KEYS=('info','messages','profile','rep','roles_bottom','roles_top','shop','social','voice')

def manifest(root):
    root=Path(root)
    entries=[]
    for key,runtime in EMOJI_KEYS.items():
        for ext in ('png','svg'):
            path=f'emoji/{key}.{ext}'
            entries.append({'key':key,'kind':'emoji','path':path,'sha256':hashlib.sha256((root/path).read_bytes()).hexdigest(),'runtime_key':runtime,'status':'candidate','discord_id':None})
    for key in ART_KEYS:
        path=f'art/{key}.jpg'
        entries.append({'key':key,'kind':'art','path':path,'sha256':hashlib.sha256((root/path).read_bytes()).hexdigest(),'status':'rights_pending','discord_id':None})
    return entries
