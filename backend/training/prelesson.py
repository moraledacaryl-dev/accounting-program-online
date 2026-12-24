"""Local approved-video declaration + two server-scored questions.

This records a learner declaration, not attention or verified viewing.
A new course/version, learner role, or video hash requires a fresh check.
"""
from fastapi import HTTPException
from fastapi.responses import FileResponse
from training.media import MediaCatalogue
from training.curriculum import VERSION, BREAKFAST_PREVIEW_ID
import re


class Prelesson:
    def __init__(self, root, lessons, connect):
        self.media=MediaCatalogue(root,lessons)
        self.lessons=lessons
        self.connect=connect
        with connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS video_prelessons (
                learner_id TEXT NOT NULL, role TEXT NOT NULL, lesson_id TEXT NOT NULL,
                version TEXT NOT NULL, revision TEXT NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0,
                passed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(learner_id,role,lesson_id,version,revision))""")

    def videos(self):
        return {key:{'revision':value['revision']} for key,value in self.media.entries().items()}

    def _entry(self, lesson_id, revision=None):
        entry=self.media.entries().get(lesson_id)
        if not entry or (revision is not None and revision!=entry['revision']):
            raise HTTPException(404,'This approved video is unavailable. Ask your trainer.')
        return entry

    def questions(self, lesson_id):
        lesson=self.lessons[lesson_id]
        first=(lesson.question, str(lesson.answer))
        second=('If a source payment or receipt already exists, should you post it again before verifying the original? Answer yes or no.', 'no') if lesson.module in {'B','C','E','F','L'} else ('May you change or invent a record only to make its total match the expected result? Answer yes or no.', 'no')
        if lesson_id == BREAKFAST_PREVIEW_ID:
            second=('Can Reception confirm today’s meals without checking the booking and service date? yes or no','no')
        if lesson_id == 'owner-overview':
            second=('Can prime cost be shown before food and labor costs are matched? Answer yes or no.', 'no')
        return (first,second)

    def state(self,learner_id,role,lesson_id,revision=None):
        entry=self._entry(lesson_id,revision)
        key=(learner_id,role,lesson_id,VERSION,entry['revision'])
        with self.connect() as db:
            row=db.execute('SELECT acknowledged,passed FROM video_prelessons WHERE learner_id=? AND role=? AND lesson_id=? AND version=? AND revision=?',key).fetchone()
        result={'revision':entry['revision'],'acknowledged':bool(row and row[0]),'passed':bool(row and row[1])}
        if result['acknowledged'] and not result['passed']:
            result['questions']=[{'id':str(i),'prompt':prompt} for i,(prompt,_) in enumerate(self.questions(lesson_id))]
        return result

    def acknowledge(self,learner_id,role,lesson_id,revision):
        entry=self._entry(lesson_id,revision)
        with self.connect() as db:
            db.execute('INSERT INTO video_prelessons VALUES(?,?,?,?,?,1,0) ON CONFLICT(learner_id,role,lesson_id,version,revision) DO UPDATE SET acknowledged=1',(learner_id,role,lesson_id,VERSION,entry['revision']))
        return self.state(learner_id,role,lesson_id,revision)

    def check(self,learner_id,role,lesson_id,revision,answers):
        current=self.state(learner_id,role,lesson_id,revision)
        if not current['acknowledged']:raise HTTPException(409,'Finish the approved video first.')
        norm=lambda x:' '.join(str(x).strip().lower().replace(',','').split())
        questions=self.questions(lesson_id)
        if len(answers)!=len(questions):raise HTTPException(422,'Answer both questions.')
        passed=all(norm(answer)==norm(expected) for answer,(_,expected) in zip(answers,questions))
        if passed:
            with self.connect() as db:
                db.execute('UPDATE video_prelessons SET passed=1 WHERE learner_id=? AND role=? AND lesson_id=? AND version=? AND revision=?',(learner_id,role,lesson_id,VERSION,revision))
        return {**self.state(learner_id,role,lesson_id,revision),'feedback':'You may start practice.' if passed else 'Review the demonstrated workflow and try again.'}

    def require(self, learner_id, role,lesson_id):
        if lesson_id in self.media.entries() and not self.state(learner_id,role,lesson_id)['passed']:
            raise HTTPException(409,'Watch the approved lesson video and pass both questions first.')

    def video(self,lesson_id,revision):
        return FileResponse(self._entry(lesson_id,revision)['path'],media_type='video/mp4',headers={'Cache-Control':'no-store'})
