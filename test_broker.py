from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import unittest
import atlas


class BindingTests(unittest.TestCase):
    def test_binding_lifecycle(self):
        with TemporaryDirectory() as folder, patch.object(atlas, "HOME", Path(folder)):
            request = SimpleNamespace(url=SimpleNamespace(scheme="http", hostname="localhost", netloc="localhost"),
                                      headers={"origin":"http://localhost"})
            with self.assertRaises(atlas.HTTPException):
                atlas.authorize_broker(request)
            request.headers["x-broker-access"] = (Path(folder) / "data/broker-access.txt").read_text()
            directory = Path(folder) / "userdata_mini"
            directory.mkdir()
            binding = atlas.BrokerBinding(account="12345678", directory=directory.as_posix())
            with patch.object(atlas.broker, "snapshot", return_value={}):
                self.assertTrue(atlas.bind_broker(binding, request)["configured"])
            with patch.object(atlas.broker, "snapshot", side_effect=atlas.broker.BrokerUnavailable("offline")):
                with self.assertRaises(atlas.HTTPException):
                    atlas.bind_broker(atlas.BrokerBinding(account="87654321", directory=str(directory)), request)
            self.assertIn("12345678", (Path(folder) / ".env.qmt").read_text())
            atlas.unbind_broker(request)
            self.assertFalse((Path(folder) / ".env.qmt").exists())
