import base64
import gzip
import json

from corridor.scripts.build_site import embed


def test_embed_round_trips_and_is_script_safe():
    data = {"name": "Brighton & Hove Albion </script>", "xg": 1.234567, "rows": [1, 2.5, None]}
    out = embed(data)
    assert "<" not in out
    got = json.loads(gzip.decompress(base64.b64decode(out)))
    assert got == {"name": "Brighton & Hove Albion </script>", "xg": 1.2346, "rows": [1, 2.5, None]}


def test_embed_is_deterministic():
    assert embed({"a": [1, 2, 3]}) == embed({"a": [1, 2, 3]})
