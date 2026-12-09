import json

import pandas as pd
import pyarrow as pa
import pytest

from gsp_maps.atlas_source import AtlasData
from tests.gsp_atlas_storage import PID, write_project


def test_maps_read_duckdb_frames_and_parameter_catalog(tmp_path):
    duckdb = pytest.importorskip('duckdb')
    expected = pd.DataFrame({'well': ['17', '18'], 'x': [10., 20.], 'y': [20., 30.],
                             'altitude_m': [100., 110.]})
    write_project(tmp_path, {'well_geo': expected})
    base = tmp_path / 'projects' / PID
    manifest = json.loads((base / 'manifest.json').read_text('utf8'))
    manifest['storage_engine'] = 'duckdb'
    (base / 'manifest.json').write_text(json.dumps(manifest), 'utf8')
    snapshot = base / 'snapshots' / manifest['snapshot']
    (snapshot / 'well_geo.parquet').unlink()
    arrow = pa.Table.from_pandas(expected)
    with duckdb.connect(str(snapshot / 'tables.duckdb')) as db:
        db.execute('CREATE TABLE _atlas_schemas(name VARCHAR, schema BLOB, rows BIGINT)')
        db.execute("INSERT INTO _atlas_schemas VALUES ('well_geo', ?, 2)", [arrow.schema.serialize().to_pybytes()])
        db.register('source', arrow)
        db.execute('CREATE TABLE well_geo AS SELECT * FROM source')
    data = AtlasData(tmp_path, PID)
    pd.testing.assert_frame_equal(data.frame('well_geo'), expected)
    assert 'altitude_m' in {x['column'] for x in data.parameters()}
