import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'goldbach-proofs-cli'))
from goldbach_cli.archive_submit import read_proof_source, detect_entry, validate_bundle
prep, bundle = sys.argv[1], sys.argv[2]
cr = [str(f) for f in Path(bundle).rglob('*.lean') if b'\r' in f.read_bytes()]
if cr:
    print('CRLF (platform rejects):', *cr, sep='\n  '); sys.exit(1)
st = json.load(open(prep, encoding='utf-8'))['gap']['statement']
kind = Path(prep).name.split('.')[-2]  # <task>.prove.json or <task>.refute.json; a statement may itself contain a negation
if kind not in ('prove', 'refute'):
    print('the prep file name must end in .prove.json or .refute.json'); sys.exit(1)
files = read_proof_source(Path(bundle))
validate_bundle(files, detect_entry(files), expected_statement=st, kind=kind)
print('VALID', len(files), 'files')
