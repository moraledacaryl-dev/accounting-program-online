import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from fastapi import HTTPException
from training.orientation import KEY, OrientationMedia
from training.media import MediaCatalogue

FRONT={"role":"front_desk","path_id":"role-front_desk"}


class TestOrientation(unittest.TestCase):
    def test_orientation_is_local_hash_checked_and_role_scoped(self):
        with tempfile.TemporaryDirectory() as temporary:
            self._check(Path(temporary))

    def _check(self, tmp_path):
        folder=tmp_path/"approved-media"
        folder.mkdir()
        path=folder/"orientation.mp4"
        path.write_bytes(b"fictional media for test only")
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        manifest=folder/"manifest.json"
        manifest.write_text(json.dumps({KEY:{"file":path.name,"sha256":digest,"approved":True}}))
        media=OrientationMedia(tmp_path)
        assert media.metadata(FRONT)=={"revision":digest}
        assert media.video(FRONT,digest).path==path
        assert media.video(FRONT,digest).headers["cache-control"]=="no-store"
        for actor in (None,{"role":"cashier","path_id":"role-front_desk"}, {"role":"front_desk","path_id":"role-owner"}):
            assert media.metadata(actor) is None
            with self.assertRaises(HTTPException) as exc:
                media.video(actor,digest)
            assert exc.exception.status_code==403
        with self.assertRaises(HTTPException) as exc:
            media.video(FRONT,"0"*64)
        assert exc.exception.status_code==404
        # Existing lesson reader excludes the orientation key even in same manifest.
        assert not MediaCatalogue(tmp_path, {"receipt"}).entries()
        path.write_bytes(b"changed")
        assert media.metadata(FRONT) is None
        with self.assertRaises(HTTPException) as exc:
            media.video(FRONT,digest)
        assert exc.exception.status_code==404
