import sys, pathlib, unittest, io
from PIL import Image
root=pathlib.Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root/'source'),str(root/'tests/fixtures')]
from utils.blackjack_render import render_round
class BlackjackArt(unittest.TestCase):
 def test_hidden_noninterference(self):
  p=[('7','♥'),('9','♣')]
  a=render_round(p,[('8','♣'),('A','♠')],reveal_dealer=False,stake=500)
  b=render_round(p,[('8','♣'),('2','♦')],reveal_dealer=False,stake=500)
  self.assertIsNotNone(a);self.assertEqual(a,b)
 def test_terminal_and_long_hand(self):
  p=[('2','♥')]*8; d=[('8','♣'),('10','♠')]
  for outcome in ['win','loss','push']:
   data=render_round(p,d,reveal_dealer=True,stake=500,outcome=outcome)
   self.assertIsNotNone(data);self.assertEqual(Image.open(io.BytesIO(data)).width,720)
 def test_no_mutation(self):
  p=[('7','♥'),('9','♣')]; d=[('8','♣'),('A','♠')]; orig=(p[:],d[:])
  render_round(p,d,reveal_dealer=False,stake=500);self.assertEqual((p,d),orig)
