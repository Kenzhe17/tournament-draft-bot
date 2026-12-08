"""Static, compact, text-first G2.3 artwork; no Discord, RNG, or storage calls."""
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
BG='#222225'; BORDER='#49484c'; PAPER='#e9e4da'; INK='#232326'; LIGHT='#ede9e2'; MUTED='#bdbabd'; BACK='#323238'; TRIM='#b8afa1'
_FONT_DIR = Path(__file__).resolve().parents[1] / 'assets_ds_server' / 'fonts'
@lru_cache(maxsize=16)
def font(size):
    for p in (_FONT_DIR/'DejaVuSans.ttf','DejaVuSans.ttf'):
        try: return ImageFont.truetype(str(p),size)
        except OSError: pass
    return ImageFont.load_default()
def board(title):
    im=Image.new('RGB',(640,300),BG); d=ImageDraw.Draw(im)
    d.rounded_rectangle((3,3,636,296),10,outline=BORDER,width=2)
    d.text((22,18),title,font=font(23),fill=LIGHT);d.text((618,20),'r!z3',font=font(18),fill=MUTED,anchor='ra'); d.line((22,55,618,55),fill=BORDER,width=2)
    return im,d
def png(im):
    with BytesIO() as b: im.save(b,format='PNG');return b.getvalue()
def num(v):
    if type(v) is not int or not 1<=v<=100: raise ValueError('invalid public number')
@lru_cache(maxsize=128)
def high_low(current, revealed=None):
    """revealed must be a confirmed public result, never an unseen next value."""
    num(current)
    if revealed is not None: num(revealed)
    im,d=board('ВЫШЕ ИЛИ НИЖЕ')
    for x,label,value in [(145,'ТЕКУЩЕЕ',current),(395,'СЛЕДУЮЩЕЕ' if revealed is None else 'РАСКРЫТО',revealed)]:
        d.text((x+50,77),label,font=font(16),fill=MUTED,anchor='mm')
        d.rounded_rectangle((x,99,x+100,237),8,fill=PAPER if value is not None else BACK,outline=TRIM,width=2)
        d.text((x+50,168),str(value) if value is not None else '?',font=font(46),fill=INK if value is not None else LIGHT,anchor='mm')
    d.text((320,168),'→',font=font(32),fill=MUTED,anchor='mm')
    d.text((320,266),'Выбери направление' if revealed is None else 'Следующее число раскрыто',font=font(18),fill=LIGHT,anchor='mm')
    return png(im)
@lru_cache(maxsize=128)
def guess_hint(low,high,remaining,direction):
    """Only public bounds and hint. No secret-number parameter."""
    num(low);num(high)
    if low>high or type(remaining) is not int or not 0<=remaining<=5 or direction not in ('higher','lower','start'): raise ValueError('invalid public hint')
    im,d=board('УГАДАЙ ЧИСЛО')
    d.text((320,106),{'higher':'БОЛЬШЕ','lower':'МЕНЬШЕ','start':'ВВЕДИ ЧИСЛО'}[direction],font=font(30),fill=LIGHT,anchor='mm')
    d.text((45,159),str(low),font=font(20),fill=LIGHT);d.text((595,159),str(high),font=font(20),fill=LIGHT,anchor='ra')
    d.rounded_rectangle((45,192,595,202),5,fill=BACK)
    a=45+round(550*(low-1)/99);b=45+round(550*(high-1)/99)
    d.rounded_rectangle((a,192,max(a+2,b),202),5,fill=TRIM)
    d.text((320,259),f'Осталось попыток : {remaining}/5',font=font(18),fill=LIGHT,anchor='mm')
    return png(im)
