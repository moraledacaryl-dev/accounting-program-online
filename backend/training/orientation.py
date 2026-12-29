"""Owner-approved local orientation media; never a graded lesson."""
from fastapi import HTTPException
from fastapi.responses import FileResponse
from training.media import MediaCatalogue

KEY = "start-here-front-desk"


class OrientationMedia:
    def __init__(self, root):
        # Share the existing approved-media directory and hash manifest; use a
        # separate key set so prelesson gates and course IDs cannot be affected.
        self.media = MediaCatalogue(root, {KEY})

    @staticmethod
    def allowed(learner):
        return bool(learner and learner.get("role") == "front_desk"
                    and learner.get("path_id") == "role-front_desk")

    def metadata(self, learner):
        if not self.allowed(learner):
            return None
        entry = self.media.entries().get(KEY)
        return {"revision": entry["revision"]} if entry else None

    def video(self, learner, revision):
        if not self.allowed(learner):
            raise HTTPException(403, "This tutorial is outside your training assignment.")
        entry = self.media.entries().get(KEY)
        if not entry or revision != entry["revision"]:
            raise HTTPException(404, "This approved tutorial is unavailable. Ask your trainer.")
        return FileResponse(entry["path"], media_type="video/mp4", headers={"Cache-Control":"no-store"})
