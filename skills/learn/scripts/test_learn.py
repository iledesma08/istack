import contextlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import learn


def item(key, **extra):
    return {'id': key, 'type': 'number', 'objective': 'O1', 'prompt': 'p', 'answer': 1, 'hints': ['h'],
            'solution': 's', 'proof': 'python: 1', **extra}


class LearnTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.day('2027-01-01')
        self.run_('new', 'topic')
        self.ws = self.root / 'topic'
        (self.ws / 'MAP.md').write_text('| O1 | Can a | |\n| O2 | Can b | O1 |\n')
        self.lesson([item('0001-q1', variants=[{'prompt': 'v', 'answer': 2, 'solution': 't', 'proof': 'u'}]),
                     item('0001-q2', type='recall', rubric=['a', 'b'])])

    def day(self, value):
        os.environ['LEARN_TODAY'] = value
        self.addCleanup(os.environ.pop, 'LEARN_TODAY', None)

    def lesson(self, items):
        path = self.ws / 'lessons/0001-a.html'
        path.write_text(f'<script type="application/json" id="exercises">{json.dumps(items)}</script>')

    def run_(self, *args):
        if args[0] == 'grade' and '--answer' not in args and '--attempt' not in args:
            waiting = self.card(args[2])['pending']
            args = (*args, '--attempt', waiting[0]['id']) if waiting else (*args, '--answer', 'x')
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = learn.main(['--root', str(self.root), *args])
        return code, out.getvalue()

    def answer(self, key='0001-q1', grade='good', stamp='s1', topic='topic', lesson='0001-a', **extra):
        """One answer as the page exports it."""
        made = {'topic': topic, 'lesson': lesson, 'id': key, 'grade': grade, 'confidence': 'think', 'hints': 0, 'answer': 'x',
                'variant': 0, 'attempt': f'{stamp}-{key}', 'at': f'{learn.today()}T10:00:00', **extra}
        path = self.root / topic / 'lessons' / f'{lesson}.html'
        found = {i['id']: i for i in learn.exercises(path)}.get(key) if path.is_file() else None
        forms = learn.versions(found) if found else []
        made.setdefault('visual', (found or {}).get('visual'))
        made.setdefault('rev', learn.revision(forms[made['variant']]) if made['variant'] < len(forms) else 'none')
        if len(made['at']) == 10:
            made['at'] += 'T10:00:00'
        return made

    def block(self, stamp='s1', grade='good', key='0001-q1', **extra):
        return {'learn': 2, 'stamp': stamp, 'topic': 'topic', 'lesson': '0001-a', 'answers': [self.answer(key, grade, stamp, **extra)]}

    def paste(self, *blocks):
        path = self.root / 'p.txt'
        path.write_text('here you go: ' + '\n'.join(b if isinstance(b, str) else json.dumps(b) for b in blocks) + ' thanks')
        return self.run_('record', str(path))

    def send(self, *answers, stamp='s1', variant=0):
        return self.paste({**self.block(stamp), 'answers': [
            self.answer(i, g, stamp, confidence=c, variant=variant) for i, g, c in answers]})

    def card(self, key='0001-q1'):
        stored = learn.load_cards(self.ws)['cards'][key]
        made = learn.plan(stored, learn.deadline(self.ws))
        return {**stored, **made, 'due': made['due'].isoformat()}

    def test_success_spaces_reviews_out_and_failure_starts_over(self):
        self.send(('0001-q1', 'good', 'think'))
        dues = [self.card()['due']]
        for _ in range(3):
            self.day(self.card()['due'])
            self.run_('grade', 'topic', '0001-q1', 'good')
            dues.append(self.card()['due'])
        self.assertEqual(dues, ['2027-01-02', '2027-01-05', '2027-01-12', '2027-01-28'])
        self.run_('grade', 'topic', '0001-q1', 'again')
        self.assertEqual((self.card()['stage'], self.card()['due']), (0, '2027-01-13'))

    def test_practice_before_the_due_date_does_not_postpone_the_review(self):
        self.send(('0001-q1', 'good', 'think'))
        self.run_('grade', 'topic', '0001-q1', 'good')
        self.assertEqual((self.card()['stage'], self.card()['due']), (0, '2027-01-02'))

    def test_deadline_shortens_the_gap(self):
        (self.ws / 'MISSION.md').write_text('Deadline: 2027-01-12\n')
        self.send(('0001-q1', 'good', 'think'))
        self.day('2027-01-02')
        self.run_('grade', 'topic', '0001-q1', 'good')
        self.assertEqual(self.card()['due'], '2027-01-04')

    def test_status_needs_every_exercise_right_and_then_a_real_gap(self):
        state = lambda: learn.summary(self.root, 'topic')
        self.assertEqual((state()['state']['O1'], state()['ready']), ('open', ['O1']))
        self.send(('0001-q1', 'good', 'think'), ('0001-q2', 'good', 'think'))
        self.assertEqual((state()['state']['O1'], list(state()['pending'])), ('taught', ['0001-q2']))
        self.run_('grade', 'topic', '0001-q2', 'good')
        self.assertEqual((state()['state']['O1'], state()['ready']), ('shown', ['O2']))
        self.day('2027-01-09')
        for key in ('0001-q1', '0001-q2'):
            self.run_('grade', 'topic', key, 'good')
        self.assertEqual(state()['state']['O1'], 'solid')

    def test_a_lapse_needs_a_new_gap_to_be_solid_again(self):
        self.lesson([item('0001-q1')])
        self.send(('0001-q1', 'good', 'think'))
        self.day('2027-01-09')
        state = lambda: learn.summary(self.root, 'topic')['state']['O1']
        for grade, expected in (('good', 'solid'), ('again', 'taught'), ('good', 'shown')):
            self.run_('grade', 'topic', '0001-q1', grade)
            self.assertEqual(state(), expected)

    def test_a_skipped_exercise_keeps_the_objective_open_and_comes_back(self):
        self.send(('0001-q1', 'good', 'think'))
        self.assertEqual(learn.summary(self.root, 'topic')['state']['O1'], 'taught')
        self.day('2027-01-02')
        self.assertIn('2 of 2 due', self.run_('review')[1])

    def test_an_answer_waits_for_its_grade_with_the_rubric_it_was_asked_with(self):
        self.lesson([item('0001-q2', type='recall', rubric=['a', 'b'], variants=[
            {'prompt': 'v', 'rubric': ['c', 'd'], 'solution': 't', 'proof': 'u'}])])
        self.send(('0001-q2', 'good', 'think'))
        self.run_('grade', 'topic', '0001-q2', 'good')
        self.day('2027-01-02')
        self.run_('review')
        self.assertEqual(learn.exercises(self.root / 'review.html')[0]['variant'], 1)
        self.send(('0001-q2', 'good', 'certain'), stamp='s2', variant=1)
        self.day('2027-01-03')
        out = self.run_('status', 'topic')[1]
        self.assertIn('  - c', out)
        self.assertNotIn('  - a', out)
        self.assertIn('Nothing is due', self.run_('review')[1])
        self.run_('grade', 'topic', '0001-q2', 'good')
        last = self.card('0001-q2')['history'][-1]
        self.assertEqual((last['at'][:10], last['grade'], last['confidence'], last['variant']), ('2027-01-02', 'good', 'certain', 1))
        self.assertEqual(self.card('0001-q2')['pending'], [])

    def test_results_count_once_but_a_later_part_is_accepted(self):
        self.assertIn('CERTAIN BUT WRONG', self.send(('0001-q1', 'again', 'certain'))[1])
        self.assertEqual(self.send(('0001-q1', 'again', 'certain'))[0], 2)
        code, out = self.send(('0001-q1', 'again', 'certain'), ('0001-q2', 'hard', 'think'))
        self.assertEqual((code, len(self.card()['history'])), (0, 1))
        self.assertIn('GRADE THIS topic 0001-q2', out)

    def test_review_asks_a_variant_and_cannot_close_the_script(self):
        self.lesson([item('0001-q1', variants=[{'prompt': 'other <\\/script>', 'answer': 2, 'solution': 't', 'proof': 'u'}])])
        self.assertIn('Nothing is due', self.run_('review')[1])
        self.send(('0001-q1', 'good', 'think'))
        self.day('2027-01-02')
        self.assertIn('1 of 1 due', self.run_('review')[1])
        found = learn.exercises(self.root / 'review.html')
        self.assertEqual((found[0]['prompt'][:5], found[0]['answer'], found[0]['topic']), ('other', 2, 'topic'))

    def test_names_cannot_leave_the_root(self):
        for name in ('../x', 'a/b', ''):
            with self.assertRaises(learn.Problem):
                learn.workspace(self.root, name)

    def test_check_catches_what_would_teach_wrong(self):
        good = {'variants': [{'prompt': 'v', 'answer': 2, 'solution': 't', 'proof': 'u'}]}
        goals = learn.objectives(self.ws)
        bad = {
            'missing proof': item('0001-a', proof=''),
            'every option needs a why': item('0001-a', type='choice', options=[{'text': 'a', 'ok': True}, {'text': 'b'}]),
            'not in MAP.md': item('0001-a', objective='O9'),
            'TeX backslash': item('0001-a', solution='\\(\x0crac{1}{2}\\)'),
            'its own prompt': item('0001-a', variants=[{'prompt': 'only'}]),
            'cannot change id': item('0001-a', variants=[{**good['variants'][0], 'id': '0001-b', 'type': 'odd'}]),
            'needs a variant': item('0001-a'),
            'too large': item('0001-a', answer=2 ** 53),
            'must start with': item('q1'),
        }
        self.assertEqual(learn.exercise_problems(item('0001-a', **good), '0001', goals), [])
        self.assertTrue(learn.exercise_problems(item('0001-a', solution='\\(a \neq b\\)'), '0001', goals))
        for expected, value in bad.items():
            self.assertIn(expected, ' '.join(learn.exercise_problems(value, '0001', goals)))

    def state(self, key='O1'):
        return learn.summary(self.root, 'topic')['state'][key]

    def test_the_day_of_study_counts_not_the_day_of_the_paste(self):
        self.lesson([item('0001-q1')])
        self.paste(self.block('pc', at='2027-01-01'))
        self.day('2027-01-14')
        self.paste(self.block('phone', at='2027-01-01'))
        self.assertEqual(self.state(), 'shown')
        self.paste(self.block('late', at='2030-01-01'))  # a wrong clock cannot invent the future
        self.assertEqual(self.card()['history'][-1]['at'][:10], '2027-01-14')

    def test_results_pasted_out_of_order_give_the_same_record(self):
        self.lesson([item('0001-q1')])
        self.day('2027-01-20')
        self.paste(self.block('b', at='2027-01-10'), 'and', self.block('a', 'again', at='2027-01-12'), self.block('c', at='2027-01-01'))
        self.assertEqual([(h['at'][:10], h['grade']) for h in self.card()['history']], [('2027-01-01', 'good'), ('2027-01-10', 'good'), ('2027-01-12', 'again')])
        self.assertEqual(self.state(), 'taught')

    def test_the_review_asks_a_form_they_have_not_just_seen(self):
        self.send(('0001-q1', 'again', 'think'))
        self.run_('grade', 'topic', '0001-q1', 'good')
        self.day('2027-01-02')
        self.run_('review')
        self.assertEqual({i['id']: i['variant'] for i in learn.exercises(self.root / 'review.html')}['0001-q1'], 1)

    def test_a_first_success_long_after_a_failure_is_not_retention(self):
        self.lesson([item('0001-q1')])
        self.send(('0001-q1', 'again', 'think'))
        self.day('2027-01-14')
        self.run_('grade', 'topic', '0001-q1', 'good')
        self.assertEqual(self.state(), 'shown')

    def test_help_and_guesses_are_never_unaided_success(self):
        self.lesson([item('0001-q1')])
        for stamp, extra in (('g', {'confidence': 'guess'}), ('h', {'hints': 2})):
            self.paste(self.block(stamp, **extra))
            self.assertEqual((self.card()['history'][-1]['grade'], self.state()), ('hard', 'taught'))
        self.assertEqual(learn.main(['--root', str(self.root), 'grade', 'topic', '0001-q1', 'good']), 2)  # no attempt, no grade

    def test_an_edited_question_loses_its_results_until_confirmed(self):
        self.lesson([item('0001-q1')])
        self.send(('0001-q1', 'good', 'think'))
        self.lesson([item('0001-q1', prompt='p, reworded')])
        self.assertEqual(self.state(), 'taught')
        self.assertIn('EDITED 0001-q1', self.run_('status', 'topic')[1])
        self.run_('same', 'topic', '0001-q1')
        self.assertEqual(self.state(), 'shown')
        self.assertIn('NOT COUNTED', self.paste(self.block('old', rev='00000000'))[1])
        self.assertEqual(len(self.card()['history']), 1)
        for change in ({'answer': 5}, {'tol': 1}, {'unit': 'V'}, {'objective': 'O2'}):  # another key, another question
            self.lesson([item('0001-q1', prompt='p, reworded', **change)])
            self.assertEqual(self.run_('same', 'topic', '0001-q1')[0], 2)
        self.assertEqual(self.state(), 'open')

    def test_a_new_answer_after_an_edit_counts_and_keeps_the_old_work(self):
        self.lesson([item('0001-q1', type='recall', rubric=['a', 'b'])])
        self.paste(self.block('one', answer='my first answer'))
        self.lesson([item('0001-q1', type='recall', rubric=['a', 'c'], objective='O2')])
        code, out = self.paste(self.block('two', answer='my second answer'))
        self.assertEqual((code, 'OLD ANSWER' in out and 'my first answer' in out), (0, True))
        card = self.card()
        self.assertEqual((card['objective'], card['pending'][0]['answer'], card['old'][0]['pending'][0]['answer']),
                         ('O2', 'my second answer', 'my first answer'))
        self.assertEqual((self.state('O1'), self.state('O2')), ('open', 'taught'))

    def test_the_order_of_the_pastes_does_not_matter(self):
        records = []
        for order in ((0, 1, 2), (2, 1, 0), (1, 2, 0)):
            learn.save_cards(self.ws, {'format': 2, 'cards': {}, 'seen': {}})
            self.day('2027-01-08')
            blocks = [self.block('a', at='2027-01-01'), self.block('b', at='2027-01-08T09:00:00'), self.block('c', 'again', at='2027-01-08T11:00:00')]
            for n in order:
                self.paste(blocks[n])
            records.append((self.card(), self.card('0001-q2')['born'], self.state()))
        self.assertEqual(records[0], records[1])
        self.assertEqual(records[0], records[2])

    def test_one_attempt_cannot_have_two_answers(self):
        self.assertEqual(self.paste(self.block('a'), self.block('a', 'again', answer='y'))[0], 2)
        self.assertEqual(learn.load_cards(self.ws)['cards'], {})

    def test_results_of_another_version_are_refused(self):
        self.assertIn('another version', self.paste({**self.block(), 'learn': 1})[1])
        no_date = self.block()
        del no_date['answers'][0]['at']
        self.assertEqual(self.paste(no_date)[0], 2)

    def test_a_topic_that_cannot_be_saved_takes_the_others_back(self):
        self.run_('new', 'other')
        (self.root / 'other/lessons/0001-a.html').write_text((self.ws / 'lessons/0001-a.html').read_text('utf-8'))
        both = self.block()
        both['answers'].append(self.answer(topic='other', stamp='o'))
        real = learn.os.replace
        def fails(new, path):
            if 'other' in str(path):
                raise PermissionError('no')
            real(new, path)
        learn.os.replace = fails
        try:
            self.assertEqual(self.paste(both)[0], 2)
        finally:
            learn.os.replace = real
        self.assertEqual(learn.load_cards(self.ws)['cards'], {})
        self.assertEqual(list(self.ws.glob('.cards-*')), [])

    @unittest.skipIf(os.name == 'nt', 'creating links needs a privilege on Windows')
    def test_a_link_to_a_topic_is_not_a_second_topic(self):
        (self.root / 'alias').symlink_to(self.ws)
        self.assertEqual(learn.topics(self.root), ['topic'])
        self.assertIn('is a link', self.run_('status', 'alias')[1])

    def test_stopping_after_the_prediction_leaves_the_practice_due(self):
        self.lesson([item('0001-p1', pre=True), item('0001-q1')])
        self.paste(self.block(key='0001-p1'))
        self.day('2027-01-05')
        self.assertIn('1 of 1 due', self.run_('review')[1])

    def test_a_renamed_lesson_keeps_its_results(self):
        self.lesson([item('0001-q1')])
        self.send(('0001-q1', 'good', 'think'))
        (self.ws / 'lessons/0001-a.html').rename(self.ws / 'lessons/0001-b.html')
        self.assertEqual(self.state(), 'shown')
        self.day('2027-01-02')
        self.run_('review')
        self.assertEqual(learn.exercises(self.root / 'review.html')[0]['lesson'], '0001-b')
        (self.ws / 'MAP.md').write_text('Known: everything\n')
        self.assertIn('0 due', self.run_('status', 'topic')[1])

    def test_a_grade_needs_the_answer_it_is_for(self):
        self.lesson([item('0001-q1', type='recall', rubric=['a', 'b'])])
        self.paste(self.block('one', answer='first'), self.block('two', answer='second', at='2027-01-01T11:00:00'))
        self.assertEqual(self.run_('grade', 'topic', '0001-q1', 'good', '--attempt', 'one-0001-q1')[0], 0)
        code, out = self.run_('grade', 'topic', '0001-q1', 'good', '--attempt', 'one-0001-q1')
        self.assertEqual((code, 'second' in out, len(self.card()['history'])), (2, True, 1))

    def test_a_repaired_error_still_comes_back_soon(self):
        self.lesson([item('0001-q1')])
        self.day('2027-01-12')
        self.paste(self.block('a', 'again', at='2027-01-01'))
        self.run_('grade', 'topic', '0001-q1', 'good')
        self.assertEqual(self.card()['due'], '2027-01-13')

    def test_a_paste_from_before_the_rename_still_counts(self):
        late = self.block('late')
        (self.ws / 'lessons/0001-a.html').rename(self.ws / 'lessons/0001-b.html')
        self.assertEqual(self.paste(late)[0], 0)
        self.assertEqual(self.card()['lesson'], '0001-b')

    def test_a_later_failure_beats_an_earlier_correction_in_chat(self):
        self.lesson([item('0001-q1')])
        self.day('2027-01-02')
        self.paste(self.block('a', 'again', at='2027-01-01T08:00:00'))
        self.run_('grade', 'topic', '0001-q1', 'good', '--answer', 'x', '--at', '2027-01-01T09:00:00')
        self.paste(self.block('b', 'again', at='2027-01-01T20:00:00'))
        self.assertEqual(self.state(), 'taught')
        self.assertEqual(self.run_('grade', 'topic', '0001-q1', 'good', '--answer', 'x', '--at', 'later')[0], 2)

    def test_a_correction_is_asked_again_the_next_day_at_any_stage(self):
        self.lesson([item('0001-q1')])
        for day in ('2027-01-01', '2027-01-02', '2027-01-05', '2027-01-12', '2027-01-28'):
            self.paste(self.block(day, at=day)) if self.day(day) is None else None
        for repaired, due in (('2027-01-30', '2027-01-31'), ('2027-02-06', '2027-02-07')):
            before = learn.load_cards(self.ws)
            self.day('2027-01-30')
            self.run_('grade', 'topic', '0001-q1', 'hard')
            self.day(repaired)
            self.run_('grade', 'topic', '0001-q1', 'good', '--answer', 'x', '--at', f'{repaired}T23:59:59')
            self.assertEqual(self.card()['due'], due)
            learn.save_cards(self.ws, before)

    def test_a_draft_does_not_stop_the_reviews(self):
        self.lesson([item('0001-q1'), item('0001-q2')])
        self.send(('0001-q1', 'good', 'think'), ('0001-q2', 'good', 'think'))
        draft = item('0002-q1')
        del draft['id']
        (self.ws / 'lessons/0002-b.html').write_text(f'<script id="exercises">{json.dumps([draft])}</script>')
        self.lesson([item('0001-q1'), {'id': '0001-q2', 'pre': True, 'type': 'number', 'prompt': 'p', 'answer': 1}])
        self.day('2027-01-02')
        out = self.run_('status', 'topic')[1]
        self.assertIn('UNREADABLE', out)
        self.assertIn('now a prediction', out)
        self.assertIn('1 of 1 due', self.run_('review')[1])

    def test_two_lessons_cannot_share_an_exercise(self):
        self.send(('0001-q1', 'good', 'think'))
        self.lesson([item('0001-q1')])
        (self.ws / 'lessons/0001-copy.html').write_text((self.ws / 'lessons/0001-a.html').read_text('utf-8'))
        self.assertIn('TWICE 0001-q1: in 0001-a and 0001-copy', self.run_('status', 'topic')[1])
        self.assertEqual(self.run_('same', 'topic', '0001-q1')[0], 2)
        self.assertEqual(self.paste(self.block('copy'))[0], 2)
        (self.ws / 'lessons/0001-copy.html').unlink()
        self.assertEqual(self.paste(self.block('copy'))[0], 0)

    def test_the_first_attempt_after_a_visual_survives_edits(self):
        self.lesson([item('0001-q1', visual='0001-v1')])
        self.vote('helped', answers=[self.answer(grade='again')])
        self.lesson([item('0001-q1', visual='0001-v1', prompt='reworded')])
        self.paste(self.block('two'))
        self.assertIn('first attempts right 0/1', self.run_('visuals')[1])

    def test_a_lost_exercise_is_reported_and_does_not_hide_the_others(self):
        self.send(('0001-q1', 'good', 'think'))
        self.lesson([item('0001-q2', type='recall', rubric=['a', 'b'])])
        self.day('2027-01-05')
        self.assertIn('LOST 0001-q1', self.run_('status', 'topic')[1])
        self.assertIn('1 of 1 due', self.run_('review', '--limit', '1')[1])
        (self.ws / 'lessons/0001-a.html').unlink()
        self.assertIn('Nothing is due', self.run_('review')[1])
        self.assertFalse((self.root / 'review.html').exists())

    def test_damaged_results_save_nothing(self):
        bad = self.block('b')
        bad['skipped'] = [1]
        self.assertEqual(self.paste(self.block('a'), bad)[0], 2)
        self.assertEqual(self.paste(self.block('a', variant=50))[0], 2)
        self.assertEqual(learn.load_cards(self.ws)['cards'], {})

    def test_two_writers_do_not_lose_results(self):
        self.lesson([item(f'0001-q{n}') for n in range(8)])
        script = Path(learn.__file__)
        running = []
        for n in range(8):
            path = self.root / f'{n}.txt'
            path.write_text(json.dumps(self.block(f's{n}', key=f'0001-q{n}')))
            running.append(subprocess.Popen(['python3', str(script), '--root', str(self.root), 'record', str(path)], stdout=subprocess.DEVNULL))
        self.assertEqual([p.wait() for p in running], [0] * 8)
        self.assertEqual([len(c['history']) for c in learn.load_cards(self.ws)['cards'].values()], [1] * 8)

    def test_a_new_deadline_and_a_weak_answer_bring_the_review_closer(self):
        self.lesson([item('0001-q1')])
        for day in ('2027-01-01', '2027-01-02', '2027-01-05', '2027-01-12', '2027-01-28'):
            self.day(day)
            self.run_('grade', 'topic', '0001-q1', 'good') if day != '2027-01-01' else self.send(('0001-q1', 'good', 'think'))
        self.assertEqual(self.card()['due'], '2027-03-04')
        (self.ws / 'MISSION.md').write_text('Deadline: 2027-02-07\n')
        self.assertEqual(self.card()['due'], '2027-01-30')
        (self.ws / 'MISSION.md').write_text('')
        self.day('2027-01-30')
        self.run_('grade', 'topic', '0001-q1', 'hard')
        self.assertEqual(self.card()['due'], '2027-02-02')

    def test_the_map_rejects_what_it_cannot_read(self):
        path = self.ws / 'MAP.md'
        path.write_text('| O1 | Evaluate a \\| b | |\n| O2 | b | O1 |\n')
        self.assertEqual(learn.objectives(self.ws)['O2']['needs'], ['O1'])
        self.assertEqual(learn.objectives(self.ws)['O1']['can'], 'Evaluate a | b')
        for text, expected in (('| O1 | a | O2 |\n| O2 | b | O1 |', 'circle'), ('| O1 | a | the basics |', 'separated by commas')):
            path.write_text(text)
            self.assertIn(expected, self.run_('status')[1])

    def test_a_page_with_two_sets_of_exercises_is_refused(self):
        path = self.ws / 'lessons/0001-a.html'
        path.write_text(path.read_text('utf-8') * 2)
        with self.assertRaises(learn.Problem):
            learn.exercises(path)

    def test_review_finds_pictures_wherever_they_are(self):
        self.lesson([item('0001-q1', type='choice', options=[{'text': "<img src='../assets/a.svg' alt='a'>", 'ok': True}, {'text': 'b'}])])
        self.send(('0001-q1', 'good', 'think'))
        self.day('2027-01-02')
        self.run_('review')
        found = learn.exercises(self.root / 'review.html')[0]
        self.assertIn("src='topic/assets/a.svg'", found['options'][0]['text'])
        for before, after in (('<img src=../a.svg>', '<img src=t/a.svg>'), ('<img srcset="../a.svg 1x, ../b.svg 2x">', '<img srcset="t/a.svg 1x, t/b.svg 2x">'),
                              ('<b style="background:url(../a.svg)">', '<b style="background:url(t/a.svg)">'), ('go to ../a, ../b', 'go to ../a, ../b'),
                              ('<img srcset=../a.svg>', '<img srcset=t/a.svg>'), ('<code>url(../a.svg) src="../b"</code>', '<code>url(../a.svg) src="../b"</code>')):
            self.assertEqual(learn.localize({'prompt': before, 'accept': [before]}, 't'), {'prompt': after, 'accept': [before]})
        self.assertIsNone(found['visual'])  # the review does not show the figure, so it proves nothing about it
        self.assertEqual(found['rev'], learn.revision(item('0001-q1', type='choice', options=[
            {'text': "<img src='../assets/a.svg' alt='a'>", 'ok': True}, {'text': 'b'}])))

    def test_a_model_travels_inside_a_script(self):
        scene = b'{"nodes":[{"name":"rotor","mesh":0}]}'
        glb = self.root / 'motor.glb'
        glb.write_bytes(b'glTF' + bytes(4) + (20 + len(scene)).to_bytes(4, 'little') + len(scene).to_bytes(4, 'little') + b'JSON' + scene)
        self.assertIn('parts: rotor', self.run_('model', 'topic', str(glb))[1])
        good = (self.ws / 'assets/motor.js').read_text('utf-8')
        self.assertIn('LEARN_MODELS', good)
        glb.write_bytes(b'glTF')
        self.assertEqual(self.run_('model', 'topic', str(glb))[0], 2)
        self.assertEqual((self.ws / 'assets/motor.js').read_text('utf-8'), good)

    @unittest.skipIf(os.name == 'nt', 'creating links needs a privilege on Windows')
    def test_the_site_holds_only_what_its_pages_use(self):
        path, site = self.ws / 'lessons/0001-a.html', self.root / '_site'
        body = path.read_text('utf-8')
        head = '<html><head><title>T</title></head><!-- old proof -->'
        (self.ws / 'MISSION.md').write_text('# Mission: private retake')
        (self.ws / 'NOTES.md').write_text('private')
        (self.ws / 'assets/used.svg').write_text('<svg/>')
        (self.ws / 'assets/design.sculta').write_text('private')
        path.write_text(head + '<img src="../assets/used.svg">' + body)
        code, out = self.run_('site', 'topic')
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(str(p.relative_to(site)) for p in (site / 'topic').rglob('*') if p.is_file()),
                         ['topic/assets/used.svg', 'topic/lessons/0001-a.html'])
        page = (site / 'topic/lessons/0001-a.html').read_text('utf-8')
        self.assertNotIn('proof', page)
        self.assertNotIn('retake', (site / 'index.html').read_text('utf-8'))
        self.assertTrue((site / '.nojekyll').is_file())
        (self.ws / 'assets/notes.svg').symlink_to(self.ws / 'NOTES.md')
        for bad in ('<a href="../NOTES.md">n</a>', '<p>/home/ana/tp</p>', '<img src="../assets/notes.svg">', '<a href="../../../x.html">x</a>',
                    '<script type="text/plain" data-code="a.py" data-from="1">x</script>'):
            path.write_text(head + bad + body)
            self.assertNotEqual(self.run_('site', 'topic')[0], 0, bad)
            self.assertNotIn(bad, (site / 'topic/lessons/0001-a.html').read_text('utf-8'))  # the good copy stays
        path.write_text(head + body)
        (self.ws / 'SOURCES.md').write_text('Repo: /x @ abc\n')
        self.assertEqual(self.run_('site', 'topic')[0], 2)

    def test_a_file_name_with_symbols_is_found_once_decoded(self):
        (self.ws / 'assets/grid#1.svg').write_text('<svg/>')
        self.lesson([item('0001-q1', prompt='<img src="../assets/grid%231.svg">')])
        code, out = self.run_('site', 'topic')
        self.assertEqual(code, 0, out)

    def test_nothing_hidden_reaches_the_site(self):
        path, site = self.ws / 'lessons/0001-a.html', self.root / '_site'
        self.lesson([item('0001-q1', prompt='live <!-- secret -->')])
        self.assertIn('hidden comment', self.run_('site', 'topic')[1])
        self.lesson([item('0001-q1', prompt='live')])
        (self.ws / 'assets/a.SVG').write_text('<svg><!-- secret --></svg>')
        for name in ('small', 'big', 'back'):
            (self.ws / f'assets/{name}.svg').write_text('<svg/>')
        path.write_text('<head><!-- <title>secret</title> --><title>Addition</title></head><img src=../assets/a.SVG><picture><source srcset="../assets/small.svg 1x, ../assets/big.svg 2x"></picture>'
                        '<p style="background:url(../assets/back.svg)"></p>' + path.read_text('utf-8'))
        self.assertEqual(self.run_('site', 'topic')[0], 0)
        made = [p for p in site.rglob('*') if p.is_file() and '_kit' not in p.parts]
        self.assertFalse([p for p in made if 'secret' in p.read_text('utf-8')])
        self.assertIn('Addition', (site / 'index.html').read_text('utf-8'))
        self.assertEqual({p.stem for p in made if p.suffix.lower() == '.svg'}, {'a', 'small', 'big', 'back'})
        path.write_text(path.read_text('utf-8') + '<script src="../../_kit/old-helper.js"></script>')
        (self.root / '_kit/old-helper.js').write_text('')
        self.assertEqual(self.run_('site', 'topic')[0], 1)

    def test_proofs_are_removed_however_the_script_is_written(self):
        path = self.ws / 'lessons/0001-a.html'
        path.write_text("<head></head><!-- " + path.read_text('utf-8') + " --><script id='exercises' type='application/json'>" + json.dumps([item('0001-q1', prompt='live')]) + '</script>')
        self.assertIn('live', self.run_('blind', str(path))[1])
        self.assertEqual(self.run_('site', 'topic')[0], 0)
        self.assertNotIn('proof', (self.root / '_site/topic/lessons/0001-a.html').read_text('utf-8'))

    def vote(self, vote, stamp='v', answers=(), **extra):
        path = self.root / 'v.txt'
        path.write_text(json.dumps({'learn': 2, 'stamp': stamp, 'topic': 'topic', 'lesson': '0001-a', 'answers': list(answers),
                                    'visuals': [{'id': '0001-v1', 'kind': 'tour', 'vote': vote, **extra}]}))
        return self.run_('record', str(path))

    def test_votes_on_visuals_are_kept_beside_the_results(self):
        self.lesson([item('0001-q1', visual='0001-v1'), item('0001-q2', type='recall', rubric=['a', 'b'])])
        self.send(('0001-q1', 'good', 'think'))
        code, out = self.vote('confused')
        self.assertEqual(code, 0)
        self.assertIn('CONFUSING VISUAL topic 0001-v1', out)
        self.assertEqual(self.vote('confused')[0], 2)
        self.assertIn('the arrow', self.vote('confused', why='the arrow')[1])
        self.assertIn('WORTH SAVING topic 0001-v1', self.vote('helped')[1])
        self.assertIn('tour: used 1, helped 1, confused 0, first attempts right 1/1', self.run_('visuals')[1])
        (self.root / '_visuals').mkdir()
        (self.root / '_visuals/queue.js').write_text('// A queue that fills and empties\n')
        self.assertIn('SAVED queue: A queue that fills and empties', self.run_('lesson', 'topic', 'next', 'Next')[1])
        self.assertEqual(self.card()['stage'], 0)

    def test_votes_and_answers_in_one_block_are_both_saved(self):
        self.vote('helped', answers=[self.answer()])
        store = learn.load_cards(self.ws)
        self.assertEqual((len(store['cards']['0001-q1']['history']), store['visuals']['0001-v1']['vote']), (1, 'helped'))

    def test_code_excerpts_must_match_the_repository(self):
        repo = self.root / 'repo'
        repo.mkdir()
        (repo / 'a.py').write_text('one\ntwo\n  three </script>\nfour\n')
        def git(*args):
            return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false', *args],
                                  check=True, capture_output=True, text=True).stdout.strip()
        git('init')
        git('add', '.')
        git('commit', '-m', 'x')
        page = '<script type="text/plain" data-code="a.py" data-from="{}">\n{}\n</script>'
        good = page.format(2, 'two\n  three <\\/script>')
        self.assertIn('Repo:', learn.code_problems(self.ws, good, 1)[0])
        (self.ws / 'SOURCES.md').write_text(f'Repo: {repo}\n')
        self.assertIn('Repo:', learn.code_problems(self.ws, good, 1)[0])  # without a commit the lesson would drift
        (self.ws / 'SOURCES.md').write_text(f'Repo: {repo} @ {git("rev-parse", "HEAD")}\n')
        (repo / 'a.py').write_text('changed later')
        self.assertEqual(learn.code_problems(self.ws, good, 1), [])
        self.assertIn('differs', learn.code_problems(self.ws, page.format(1, 'two'), 1)[0])
        self.assertIn('not in', learn.code_problems(self.ws, good.replace('a.py', 'b.py'), 1)[0])

    def test_a_page_seen_without_its_kit_says_so(self):
        self.run_('lesson', 'topic', 'other', 'Other', '--lang', 'en')
        page = self.ws / 'lessons/0002-other.html'
        self.assertIn('class="nokit"', page.read_text('utf-8'))
        self.assertNotIn('%UNSTYLED%', page.read_text('utf-8'))
        self.assertIn('.nokit { display: none; }', (self.root / '_kit/lesson.css').read_text('utf-8'))
        page.write_text(page.read_text('utf-8').replace('class="nokit"', ''), 'utf-8')
        self.assertIn('no notice for viewers', self.run_('check', str(page))[1])

    def test_a_fold_keeps_the_page_and_refuses_cut_sentences(self):
        page = self.root / 'made.html'
        page.write_text('<html>folded</html>')
        doc = {'id': 'x1', 'title': 'A "b"', 'provenance': {'local': False, 'model': 'm'}, 'sections': [{'units': [1, 2]}]}
        calls = []

        def fake(*command):
            calls.append(command)
            return json.dumps(doc) if command[0] == 'get' else f'{page}\n'
        with mock.patch.object(learn, 'textfold', fake):
            code, out = self.run_('fold', 'topic', 'paper', 'https://example.com', '--lang', 'es')
            self.assertEqual(code, 0)
            self.assertIn('fold-paper.html#level=takeaway&amp;lang=es', out)
            self.assertIn('A &quot;b&quot;', out)
            self.assertEqual((self.ws / 'assets/fold-paper.html').read_text('utf-8'), page.read_text('utf-8'))
            self.assertEqual(calls[0], ('get', 'https://example.com', '--json', '--lang', 'es'))
            doc['provenance']['local'] = True
            self.assertEqual(self.run_('fold', 'topic', 'other', 'x')[0], 2)
        self.assertFalse((self.ws / 'assets/fold-other.html').exists())
        with mock.patch.object(learn.shutil, 'which', lambda _: None):
            self.assertIn('uv tool install textfold==', self.run_('fold', 'topic', 'other', 'x')[1])

    def test_live_figures_take_the_place_of_their_pictures(self):
        def folded(*alts):
            blocks = [{'k': 'fig', 'html': f'<img alt="{learn.escape(a)}" src="data:x">'} for a in alts]
            data = json.dumps({'blocks': blocks, 'other': '</p>'}).replace('</', '<\\/')
            return f'<head></head><script type="application/json" id="paper-data">{data}</script>'
        assets = self.ws / 'assets'
        text = 'a\n\n![El "rotor" gira](motor.html)\n\n![Foto](foto.png)\n'
        live = learn.LIVE.findall(text)
        self.assertEqual(live, [('El "rotor" gira', 'motor.html')])
        with mock.patch.object(learn, 'height_of', lambda page, width: width):
            made = learn.put_live(folded('Foto', 'El "rotor" gira'), live, assets)
            blocks = json.loads(learn.DATA.search(made)[2])['blocks']
            self.assertIn('<img', blocks[0]['html'])
            self.assertIn('src="motor.html"', blocks[1]['html'])
            page = learn.Page()
            page.feed(made)
            self.assertIn('motor.html', page.links)
            with self.assertRaises(learn.Problem):
                learn.put_live(folded('Foto'), live, assets)
        source = self.root / 'mine.md'
        source.write_text(text)
        self.assertIn('not in', self.run_('fold', 'topic', 'mine', str(source))[1])

    def test_a_published_lesson_leads_back_to_the_index(self):
        page = self.ws / 'lessons/0001-a.html'
        page.write_text('<html lang="es"><head></head><body><main>x</main></body></html>')
        self.assertEqual(self.run_('site', 'topic')[0], 0)
        made = self.root / '_site/topic/lessons/0001-a.html'
        self.assertIn('href="../../index.html"', made.read_text('utf-8'))
        self.assertTrue((made.parent / '../../index.html').resolve().is_file())
        self.assertNotIn('index.html', page.read_text('utf-8'))

    def test_a_fold_alone_is_not_the_visual_of_a_lesson(self):
        page = learn.Page()
        page.feed('<figure id="0001-v-a" data-visual="fold"></figure>')
        self.assertEqual(len(learn.figure_problems(page, '0001')), 1)
        page.feed('<figure id="0001-v-b" data-visual="chart"></figure>')
        self.assertEqual(learn.figure_problems(page, '0001'), [])

    def test_open_serves_only_this_folder_to_this_computer(self):
        server = subprocess.Popen([sys.executable, learn.__file__, '--root', str(self.root), 'serve'], stderr=subprocess.DEVNULL)
        self.addCleanup(server.wait)
        self.addCleanup(server.terminate)
        for _ in range(100):
            if learn.serves(self.root):
                break
            time.sleep(0.05)
        code, url = self.run_('open', '--print', str(self.ws / 'lessons/0001-a.html'))
        self.assertEqual(code, 0)
        self.assertIn(b'exercises', urlopen(url.strip()).read())
        self.assertEqual(urlopen(url.split('/topic')[0] + '/_kit/lesson.css').status, 200)
        with self.assertRaises(HTTPError):
            urlopen(Request(url.strip(), headers={'Host': 'example.com'}))
        with self.assertRaises(HTTPError):
            urlopen(url.split('/topic')[0] + '/../../etc/passwd')
        self.assertEqual(self.run_('open', '--print', '/etc/hostname')[0], 2)

    def test_a_lesson_needs_a_visual_or_a_reason(self):
        def problems(html):
            page = learn.Page()
            page.feed(html)
            return learn.figure_problems(page, '0001')
        self.assertEqual(problems('<main><figure id="0001-v1" data-visual="3d"></figure></main>'), [])
        self.assertEqual(problems('<main data-no-visual="a list of names"></main>'), [])
        self.assertEqual(len(problems('<main></main>')), 1)
        self.assertEqual(len(problems('<main><figure id="v1" data-visual="art"></figure></main>')), 2)


if __name__ == '__main__':
    unittest.main()
