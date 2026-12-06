import copy
import unittest
from services import history_kz as h

class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.data=h.load_catalog()
        self.entry=self.data['entries'][0]
    def test_catalog(self):
        self.assertEqual(h.validate_catalog(self.data),[])
        self.assertEqual(len(self.data['entries']),234)
        self.assertTrue(all(e['enabled'] for e in self.data['entries']))
        self.assertEqual(set(e['category'] for e in self.data['entries']),h.CATEGORIES)
        self.assertEqual(set(e['difficulty'] for e in self.data['entries']),set(h.DIFFICULTIES))
    def test_all_answers(self):
        for entry in self.data['entries']:
            cfg=h.make_config(entry)
            for a in entry['accepted']:
                self.assertTrue(h.correct(cfg,a),entry['id'])
                self.assertTrue(h.correct(cfg,' '+a.upper()+' '),entry['id'])
            self.assertFalse(h.correct(cfg,'wrong response'))
    def test_kazakh_letters_preserved(self):
        self.assertTrue(h.answer_matches('  ҚАЗАҚ  ',['қазақ']))
        self.assertFalse(h.answer_matches('казак',['қазақ']))
        self.assertFalse(h.answer_matches('абай!',['абай']))
        self.assertFalse(h.answer_matches('жауап: абай',['абай']))
        self.assertTrue(h.answer_matches('1465 — 1466',['1465–1466']))
        self.assertTrue(h.answer_matches('1771 жыл',['1771','1771 жыл']))
        self.assertFalse(h.answer_matches('1771 немесе 1772',['1771']))
        self.assertFalse(h.answer_matches('17 71',['1771']))
    def test_snapshot(self):
        entry=copy.deepcopy(self.entry); cfg=h.make_config(entry)
        old=cfg['accepted'][:]; entry['accepted'].append('changed')
        self.assertEqual(cfg['accepted'],old)
    def test_active_does_not_expose_keys(self):
        cfg=h.make_config(self.entry)
        card=h.active_text(cfg,'350 монета',1234)
        self.assertNotIn('answer',card); self.assertNotIn('accepted',card)
        self.assertNotIn('source_refs',card); self.assertNotIn('Баяу режим',card['meta'])
        self.assertIn('Баяу режим: 5 сек.',h.active_text(cfg,'350 монета',1234,slowmode_applied=True)['meta'])
    def test_final_answer(self):
        cfg=h.make_config(self.entry)
        self.assertEqual(h.final_text(cfg,None)['answer'],cfg['answer'])
        self.assertEqual(h.final_text(cfg,123,'350 монета',4.8)['winner'],'<@123>')
    def test_invalid_import(self):
        for key,value in [('accepted',[None]),('category',[]),('question',False),('answer',3),('enabled','yes'),('difficulty',[]),('source_refs',[])]:
            d=copy.deepcopy(self.data);d['entries'][0][key]=value
            self.assertTrue(h.validate_catalog(d),key)
    def test_duplicate(self):
        d=copy.deepcopy(self.data); d['entries'].append(copy.deepcopy(d['entries'][0]));self.assertTrue(h.validate_catalog(d))
    def test_repeat_answers_allowed(self):
        d=copy.deepcopy(self.data);d['entries'][1]['answer']=d['entries'][0]['answer'];d['entries'][1]['accepted']=d['entries'][0]['accepted'][:];self.assertEqual(h.validate_catalog(d),[])
    def test_unsafe(self):
        d=copy.deepcopy(self.data);d['entries'][0]['question']='@everyone бұл сұрақ па?';self.assertTrue(h.validate_catalog(d))
    def test_wrong_type(self):
        self.assertTrue(h.validate_catalog(None));self.assertTrue(h.validate_catalog({'entries':[42]}))

if __name__=='__main__': unittest.main()
