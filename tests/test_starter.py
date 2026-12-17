"""Dry simulation package checks. No live game or personal profile files."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import os
import sys
import unittest
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'client'))
import starter


class StarterTests(unittest.TestCase):
    def setUp(self):
        self.car=SimpleNamespace(car='car')
        self.main=SimpleNamespace(closed=True,pit=False,road=False,track='track',
                layout='layout',length=2100.,xyz=np.arange(36.).reshape(-1,3))
        self.row=dict(ms=85000,v=[92]*64,brake=[31]*64,optimized=True)
        self.layout=dict(length=self.main.length,geometry=starter.fingerprint(self.main),
                         cars={'car':self.row})
        self.tracks={'track':{'layout':self.layout}}

    def test_copy_and_exact_match(self):
        with patch.object(starter,'_load',return_value=self.tracks):
            data=starter.lookup(self.car,self.main)
            self.assertEqual(data,self.row)
            data['v'][0]=0
            data['brake'][:]=[]
            self.assertEqual(starter.lookup(self.car,self.main),self.row)
            self.assertIsNone(starter.lookup(SimpleNamespace(car='other'),self.main))
            self.assertIsNone(starter.lookup(None,None))
            for field,value in [('layout','other'),('track','other'),('length',2101.),
                    ('xyz',self.main.xyz[::-1]),('closed',False),('pit',True),('road',True)]:
                with self.subTest(field=field),patch.object(self.main,field,value):
                    self.assertIsNone(starter.lookup(self.car,self.main))

    def test_invalid_values(self):
        with patch.object(starter,'_load',return_value=self.tracks):
            for data in (dict(ms=-1),dict(ms=True),dict(optimized=1),dict(v=[88]*63),
                          dict(v=[431]*64),dict(brake=[-1]*64),dict(brake=[101]*64)):
                with patch.dict(self.row,data):
                    self.assertIsNone(starter.lookup(self.car,self.main))

    def test_version_and_source(self):
        doc=dict(format=starter.FORMAT,pace=.9,wet=False,hz=20,segments=64,
                 source='model-only',tracks=self.tracks)
        self.assertTrue(starter._valid(doc))
        for update in (dict(format='unknown'),dict(wet=True),dict(hz=10),
                       dict(segments=32),dict(source='other'),dict(pace=1.)):
            self.assertFalse(starter._valid(dict(doc,**update)))

    def test_missing_baselines(self):
        with patch.object(Path, 'stat', side_effect=FileNotFoundError):
            starter._load.cache_clear()
            self.assertIsNone(starter.lookup(self.car, self.main))
        starter._load.cache_clear()
