"""G1.1 visual-only Blackjack renderer. Input is a persisted round snapshot."""
from __future__ import annotations
import io
import logging
from functools import lru_cache
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from games.blackjack_engine import Card, RED_SUITS, hand_total

logger = logging.getLogger(__name__)
FONT_DIR = Path(__file__).resolve().parents[1] / 'assets_ds_server' / 'fonts'
BG='#222225'; BORDER='#49484c'; PAPER='#e9e4da'; INK='#232326'; RED='#813f48'; LIGHT='#ede9e2'; MUTED='#bdbabd'; BACK='#323238'
W=720; PAD=22; GAP=8; CW=66; CH=96; COL=330; MAX_COLS=4

@lru_cache(maxsize=32)
def _font(size, bold=False):
    name='DejaVuSans-Bold.ttf' if bold else 'DejaVuSans.ttf'
    for p in (FONT_DIR/name, name):
        try: return ImageFont.truetype(str(p),size)
        except OSError: pass
    return ImageFont.load_default()


def _visible(player, dealer, reveal_dealer):
    if len(player)+len(dealer)>52: raise ValueError('invalid deck size')
    # Never pass hidden dealer ranks or suits to drawing/animation code.
    return tuple(player), tuple(dealer) if reveal_dealer else tuple(dealer[:1])+(None,)*max(0,len(dealer)-1)


def _card(d,x,y,c):
    d.rounded_rectangle((x+2,y+4,x+CW+2,y+CH+4),radius=7,fill='#19191c')
    d.rounded_rectangle((x,y,x+CW,y+CH),radius=7,fill=PAPER,outline='#b5ad9f',width=2)
    if c is None:
        d.rounded_rectangle((x+5,y+5,x+CW-5,y+CH-5),radius=4,fill=BACK)
        cx=x+CW//2;cy=y+CH//2
        d.ellipse((cx-18,cy-18,cx+18,cy+18),outline='#b5b5b5',width=2)
        d.ellipse((cx-14,cy-14,cx+14,cy+14),outline='#888888',width=1)
        d.polygon([(cx,cy-13),(cx+4,cy-4),(cx+13,cy),(cx+4,cy+4),(cx,cy+13),(cx-4,cy+4),(cx-13,cy),(cx-4,cy-4)],fill='#ededed')
        return
    rank,suit=c; color=RED if suit in RED_SUITS else INK
    d.text((x+8,y+6),rank,font=_font(18,True),fill=color)
    d.text((x+9,y+28),suit,font=_font(17),fill=color)
    d.text((x+CW/2,y+CH/2+5),suit,font=_font(30),fill=color,anchor='mm')
    d.text((x+CW-7,y+CH-7),rank,font=_font(15,True),fill=color,anchor='rb')


def _render_visible(player,dealer,*,reveal_dealer,stake,outcome,progress=1.0):
    rows=max(1,(max(len(player),len(dealer))+MAX_COLS-1)//MAX_COLS)
    top=91; bottom=53; height=top+rows*(CH+GAP)+bottom
    img=Image.new('RGB',(W,height),BG); d=ImageDraw.Draw(img)
    d.rounded_rectangle((3,3,W-4,height-4),radius=12,outline=BORDER,width=2)
    d.text((PAD,18),'BLACKJACK',font=_font(22,True),fill=LIGHT)
    d.text((W-PAD,22),'r!z3',font=_font(17,True),fill=MUTED,anchor='ra')
    d.line((PAD,52,W-PAD,52),fill=BORDER,width=1)
    d.line((W//2,66,W//2,height-bottom),fill=BORDER,width=1)
    def hand(x0,cards,label,total,animate=False):
        d.text((x0,63),label,font=_font(18,True),fill=LIGHT)
        d.text((x0+COL-6,63),str(total),font=_font(18,True),fill=LIGHT,anchor='ra')
        for i,c in enumerate(cards):
            x=x0+(i%MAX_COLS)*(CW+GAP); y=top+(i//MAX_COLS)*(CH+GAP)
            # Only the actual last visible player card enters. Never
            # animate a random/fabricated result or reveal hidden ranks.
            if animate and i==len(cards)-1 and progress<1:
                # Blend a self-contained tile, so no moving pixels can
                # cover labels, neighbouring cards or the dealer's hand.
                tile=Image.new('RGB',(CW+5,CH+6),BG)
                _card(ImageDraw.Draw(tile),0,0,c)
                area=img.crop((x,y,x+tile.width,y+tile.height))
                img.paste(Image.blend(area,tile,0.12+0.88*progress),(x,y))
            else:
                _card(d,x,y,c)
    hand(PAD,dealer,'ДИЛЕР',hand_total(dealer) if reveal_dealer else '?')
    hand(W//2+PAD,player,'ВЫ',hand_total(player),True)
    y=height-bottom+10
    d.line((PAD,y-5,W-PAD,y-5),fill=BORDER)
    state={'win':'ПОБЕДА','loss':'ПОРАЖЕНИЕ','push':'ВОЗВРАТ'}.get(outcome,'ВАШ ХОД')
    d.text((PAD,y+8),state,font=_font(18,True),fill=LIGHT)
    d.text((W-PAD,y+8),f'СТАВКА {stake:,}' if stake else 'БЕЗ СТАВКИ',font=_font(15),fill=MUTED,anchor='ra')
    return img


def render_round(player:list[Card],dealer:list[Card],*,reveal_dealer:bool,stake:int=0,outcome:str|None=None)->bytes|None:
    """Drop-in PNG interface; existing text fallback retained."""
    try:
        p,d=_visible(player,dealer,reveal_dealer)
        img=_render_visible(p,d,reveal_dealer=reveal_dealer,stake=stake,outcome=outcome if reveal_dealer else None)
        with io.BytesIO() as b:
            img.save(b,format='PNG',compress_level=6);return b.getvalue()
    except Exception:
        logger.warning('blackjack render failed; using text fallback');return None


