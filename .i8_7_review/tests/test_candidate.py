import sys, pathlib, unittest, io
from fractions import Fraction
from PIL import Image
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'source'))
from game_balance_g3 import *
from utils.g2_board import high_low,guess_hint
class TestCandidate(unittest.TestCase):
 def test_caps_every_integer(self):
  for game,r in RULES.items():
   for b in range(MIN_BET,r.max_bet+1):
    self.assertLessEqual(settlement(game,b,'win')-b,MAX_NET_PROFIT)
    self.assertEqual(settlement(game,b,'loss'),0)
 def test_limits(self):
  for game,r in RULES.items():
   for b in [99,r.max_bet+1,True,100.0]:
    with self.assertRaises(ValueError):validate_new_bet(game,b)
 def test_payouts(self):
  self.assertEqual([settlement(g,r.max_bet,'win')-r.max_bet for g,r in RULES.items()],[9000,9480,9800,9960])
 def test_high_low_exact(self):
  v=[1]*100
  for _ in range(5): v=[max(sum(v[:i+1]),sum(v[i:])) for i in range(100)]
  self.assertEqual(Fraction(sum(v),100**6),Fraction(65753493,312500000))
 def test_rtp(self):
  self.assertEqual(Fraction(1,2)*Fraction(160,100),Fraction(4,5))
  self.assertEqual(Fraction(31,100)*Fraction(258,100),Fraction(7998,10000))
 def test_boards(self):
  for b in [high_low(42),high_low(42,73),guess_hint(41,70,3,'higher'),guess_hint(1,69,3,'lower')]:
   self.assertEqual(Image.open(io.BytesIO(b)).size,(640,300));self.assertLess(len(b),100000)
 def test_invalid_board(self):
  for f,a in [(high_low,(0,)),(guess_hint,(70,41,3,'higher'))]:
   with self.assertRaises(ValueError):f(*a)
 def test_invite(self):self.assertEqual(INVITE_REP,3)
if __name__=='__main__':unittest.main()
