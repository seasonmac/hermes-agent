import json
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from private_html_smoke import CHROME
import private_html_smoke


@unittest.skipUnless(Path(CHROME).is_file(),"requires Chrome")
class TextareaValues(unittest.TestCase):
    def test_fill_carries_original_crlf_and_records_normalized_dom_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            src=root/"form.html"
            src.write_text("<textarea id=t></textarea><button onclick=\"document.querySelector('output').textContent=JSON.stringify(t.value)\">Inspect</button><output></output>")
            fixture="a\r\nb\rc"
            steps=[dict(op="fill",selector="#t",value=fixture),dict(op="click",selector="button"),
                   dict(op="assert_text",selector="output",contains='"a\\nb\\nc"')]
            result=subprocess.run([sys.executable,private_html_smoke.__file__,"--artifact",str(src),"--sha256",sha256(src.read_bytes()).hexdigest(),"--evidence",str(root/"proof")],
                                  input=json.dumps({"steps":steps}),capture_output=True,text=True,check=False)
            receipt=json.loads(result.stdout)
            self.assertEqual(receipt["status"],"passed",receipt.get("error"))
            self.assertEqual(receipt["steps"][0]["step"]["value"],fixture)
            self.assertEqual(receipt["steps"][0]["input_observed"]["value"],"a\nb\nc")
