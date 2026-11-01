"""Coordinate/angle contracts and refusal cases for the optional survey route."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as E

sys.path[:0] = [str(Path(__file__).resolve().parents[1]/'src')]
from surpac_bridge.survey_adjustment import network_xml, parse_adjustment, validate_network, adjust


def network():
    return dict(coordinate_convention='LOCAL_METRE_EN_Z_UP',
        standard_deviation_evidence='Synthetic explicitly chosen total errors, not field accuracy',
        stations=[dict(id=name,x=x,y=y,z=z,code=code,fixed_xy=fixed)
            for name,x,y,z,code,fixed in [('A',1000,2000,100,'CONTROL',True),
                ('B',1100,2000,101,'CONTROL',True),('C',1100,2100,102,None,False)]],
        observations=[{'kind':'horizontal_distance','from':'B','to':'C','value_m':100,'sd_m':.005},
            {'kind':'azimuth','from':'B','to':'C','value_degrees':0,'sd_arcseconds':3},
            {'kind':'horizontal_angle','at':'B','backsight':'A','foresight':'C',
             'value_degrees':90,'sd_arcseconds':3}])


OUTPUT = b'''<gama-local-adjustment xmlns="http://www.gnu.org/software/gama/gama-local-adjustment">
<network-processing-summary><project-equations><equations>3</equations><unknowns>2</unknowns>
<degrees-of-freedom>1</degrees-of-freedom><defect>0</defect><connected-network/></project-equations>
<standard-deviation><ratio>0.5</ratio><failed/></standard-deviation></network-processing-summary>
<coordinates><fixed><point><id>A</id><x>2000</x><y>1000</y></point>
<point><id>B</id><x>2000</x><y>1100</y></point></fixed>
<adjusted><point><id>C</id><x>2099.999</x><y>1100.002</y></point></adjusted></coordinates>
</gama-local-adjustment>'''


class SurveyTests(unittest.TestCase):
    def test_named_en_coordinates_and_all_uncertainty_units_are_explicit(self):
        root = E.fromstring(network_xml(network()))
        ns={'g':'http://www.gnu.org/software/gama/gama-local'}
        point = root.find('g:network/g:points-observations/g:point',ns)
        self.assertEqual((point.get('x'),point.get('y')),('2000','1000'))
        obs = root.find('g:network/g:points-observations/g:obs',ns)
        self.assertEqual(float(obs[0].get('stdev')),5)
        self.assertAlmostEqual(float(obs[1].get('stdev'))*.324,3)
        self.assertAlmostEqual(float(obs[2].get('val')),100)

    def test_readback_restores_en_preserves_z_null_code_and_failed_weight_check(self):
        result=parse_adjustment(OUTPUT,network())
        c=result['stations'][2]
        self.assertEqual((c['x'],c['y'],c['z']),(1100.002,2099.999,102))
        self.assertIsNone(c['code'])
        self.assertFalse(result['z_adjusted'])
        self.assertFalse(result['variance_factor_test_passed'])
        self.assertFalse(result['field_accuracy_or_qaqc_approval'])

    def test_missing_unknown_fixed_or_singular_outputs_do_not_produce_approved_points(self):
        for raw in (OUTPUT.replace(b'<defect>0',b'<defect>1'),
                    OUTPUT.replace(b'<equations>3',b'<equations>2'),
                    OUTPUT.replace(b'<id>C',b'<id>UNKNOWN'),
                    OUTPUT.replace(b'<x>2000</x>',b'<x>2001</x>',1),
                    OUTPUT.replace(b'<degrees-of-freedom>1',b'<degrees-of-freedom>0'),
                    OUTPUT.replace(b'<x>2099.999',b'<x>NaN'),
                    OUTPUT.replace(b'<connected-network/>',b'')):
            with self.assertRaises(ValueError):
                parse_adjustment(raw,network())

    def test_external_xml_entities_and_unrelated_formats_refuse(self):
        for raw in (b'<!DOCTYPE X>'+OUTPUT,b'<!ENTITY X "bad">'+OUTPUT,b'<unrelated/>'):
            with self.assertRaises(ValueError):
                parse_adjustment(raw,network())

    def test_accuracy_and_direction_conventions_are_never_guessed(self):
        cases=[]
        for key,value in [('coordinate_convention','unknown'),('standard_deviation_evidence','')]:
            n=network();n[key]=value;cases.append(n)
        n=network();n['observations'][0]['sd_m']=0;cases.append(n)
        n=network();n['observations'][1]['value_degrees']=-1;cases.append(n)
        n=network();n['observations'][2]['foresight']='missing';cases.append(n)
        n=network();n['stations'][2]['id']='a';cases.append(n)
        n=network();n['stations'][2]['x']=float('nan');cases.append(n)
        n=network();n['observations'][0]['centering']='missing';cases.append(n)
        for n in cases:
            with self.assertRaises(ValueError):
                validate_network(n)

    def test_unpinned_or_missing_external_program_cannot_execute(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'gama-local.exe'
            with self.assertRaises(ValueError):
                adjust(Path(tmp),network(),path)
            path.write_bytes(b'not a trusted solver')
            with self.assertRaisesRegex(ValueError,'pinned'):
                adjust(Path(tmp),network(),path)
            self.assertFalse((Path(tmp)/'network.xml').exists())


if __name__=='__main__':
    unittest.main()
