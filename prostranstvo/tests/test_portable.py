import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from portable import broker, chain, package, worker


ORDER = b'["INT1",7,[["MULTIPLY",3],["ADD",5]]]'


class PortableTest(unittest.TestCase):
    def test_examples(self):
        for raw, expected in ((ORDER, 26),
                              (b'["INT1",7,[["SUBTRACT",10],["CLAMP",-1,3]]]', -1),
                              (b'["INT1",-2147483648,[["MULTIPLY",-1]]]', -2147483648),
                              (b'["INT1",2147483647,[["ADD",1],["CLAMP",-3,3]]]', -3)):
            self.assertEqual(chain.apply(chain.decode(raw)), expected)

    def test_bad_orders_do_not_reach_platform_code(self):
        invalid = [b"", b"{}", b'["INT1",3,[]]', b'["INT1",3,[["OTHER",2]]]',
                   b'["INT1",3,[["ADD",true]]]', b'["INT1",3,[["ADD",1,2]]]',
                   b'["INT1",3,[["CLAMP",4,4]]]', b'["INT1",3,[["ADD",1000]]]',
                   b'["INT1",2147483648,[["ADD",1]]]', b'["INT1",0,[["ADD",0],["ADD",0],["ADD",0],["ADD",0],["ADD",0]]]',
                   b'["INT1",false,[["ADD",1]]]', ORDER + ORDER, b" "*1025]
        with patch.object(sys, "platform", "linux"), patch("portable.broker.linux") as launch:
            for raw in invalid:
                with self.subTest(raw=raw[:60]), self.assertRaises(ValueError):
                    broker.execute(raw)
            launch.assert_not_called()

    def test_no_retry_after_failure_or_invalid_output(self):
        for code, out in ((0, b'["INT1",true]'), (0, b'["INT1",0,1]'), (2, b'["INT1",26]'),
                          (0, b"[]"), (0, b"0"*257), (2, b'["BLOCK","child"]')):
            with patch.object(sys, "platform", "linux"), patch("portable.broker.linux",
                    return_value=(code, out)) as launch, self.assertRaises(RuntimeError):
                try:
                    broker.execute(ORDER)
                finally:
                    launch.assert_called_once()

    def test_no_platform_fallback(self):
        with patch.object(sys, "platform", "other"), patch("subprocess.run") as start:
            with self.assertRaises(RuntimeError):
                broker.execute(ORDER)
            start.assert_not_called()

    def test_no_task_after_failed_probe(self):
        with patch("portable.worker.probes", return_value="loopback"), patch("portable.worker.chain.apply") as work, \
                patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(worker.main(), 2)
            work.assert_not_called()

    def test_corrupt_python_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "python.zip"
            archive.write_bytes(b"bad")
            target = Path(tmp) / "out"
            with self.assertRaises(ValueError):
                package.assemble(target, archive)
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
