"""memory_record's closest record: the reply names the closest existing record when one is close, the write never
blocked or changed; and the same text again with supersedes sets the link on the writer's own earlier record, once,
when it has none. A temporary store, no network."""

import unittest
from unittest import mock

from parsica_chronicle.gates import jaccard, nearest_below_bar, words
from parsica_chronicle.store import Store

from helpers import make_ctx, ok, open_session, record_id

A1 = "The staging site runs on one virtual machine behind one static address with Caddy ending TLS"
A2 = A1 + " and the service on the inner network"    # 80% of A1's terms, no figure: the link rule names no update
SIBLING = "Since October the staging site has run on one virtual machine with Caddy ending TLS"   # 53% of A2's
FAR = "Zanzibar is the codename of the backup unit that copies the database nightly"


class NearestTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.sid = open_session(self.ctx)

    def record(self, text, session=None, **args):
        return ok(self.ctx, "memory_record", session=session or self.sid, kind="fact", source="stated", text=text, **args)

    def recent_ids(self):
        return [line.split()[0] for line in ok(self.ctx, "memory_recent", session=self.sid).splitlines()
                if line.startswith("r_")]

    def test_the_reply_names_the_closest_record_and_the_same_text_with_supersedes_sets_the_link(self):
        a = record_id(self.record(A1))
        reply = self.record(A2)
        b = record_id(reply)
        share = f"{jaccard(words(A1), words(A2)):.0%}"
        self.assertIn(f"nearest existing record: {a} ({share} of their words shared, ", reply)
        self.assertIn(A1, reply)
        self.assertIn(f"If this record replaces it, write this record again with supersedes {a}", reply)
        self.assertEqual(self.ctx.store.stats()["counts"]["records"], 2)       # the write stood
        again = self.record(A2, supersedes=a)
        self.assertIn(f"already in the store as {b} (the same text); its sighting count is now 2", again)
        self.assertIn(f"{b} now supersedes {a}: the link was set on your earlier write", again)
        self.assertEqual(self.ctx.store.get_record(b)["supersedes"], a)
        self.assertEqual(self.ctx.store.get_record(a)["superseded_by"], b)
        recent = self.recent_ids()
        self.assertIn(b, recent)
        self.assertNotIn(a, recent)
        found = ok(self.ctx, "memory_search", session=self.sid, query="Caddy TLS static address")
        self.assertIn(f"SUPERSEDED by {b}: kept for history", found)
        self.assertEqual(self.ctx.store.stats()["counts"]["records"], 2)       # nothing written, nothing deleted
        once_more = self.record(A2, supersedes=a)
        self.assertIn(f"It already supersedes {a}; the link is set once and stays.", once_more)

    def test_nothing_close_means_no_line(self):
        self.record(A1)
        reply = self.record(FAR)
        self.assertNotIn("nearest existing record", reply)

    def test_a_write_with_supersedes_gets_no_nearest_line(self):
        a = record_id(self.record(A1))
        self.record(SIBLING)                                     # close to A2 too, and not superseded
        reply = self.record(A2, supersedes=a)
        self.assertIn(f"{a} is now superseded by", reply)
        self.assertNotIn("nearest existing record", reply)       # the writer named what it replaces already

    def test_the_nearest_line_skips_superseded_records(self):
        a = record_id(self.record(A1))
        b = record_id(self.record(SIBLING, supersedes=a))      # 64% of A1's terms: its own record, not a repeat
        self.assertEqual(self.ctx.store.get_record(a)["superseded_by"], b)
        reply = self.record(A2)
        self.assertIn(f"nearest existing record: {b} (", reply)
        self.assertNotIn(f"nearest existing record: {a} (", reply)

    def test_the_link_is_only_for_the_writers_own_record(self):
        other = open_session(self.ctx)
        a = record_id(self.record(A1, session=other))
        b = record_id(self.record(A2, session=other))
        reply = self.record(A2, supersedes=a)                    # this session repeats another session's record
        self.assertIn(f"The link was not set: {b} was written by session {other}, not this one", reply)
        self.assertIsNone(self.ctx.store.get_record(b)["supersedes"])

    def test_no_loop_and_not_itself(self):
        a = record_id(self.record(A1))
        b = record_id(self.record(FAR))
        c = record_id(self.record(A2, supersedes=b))
        self.assertEqual(self.ctx.store.get_record(c)["supersedes"], b)
        reply = self.record(FAR, supersedes=c)                   # b repeated, asked to supersede c, which supersedes b
        self.assertIn(f"The link was not set: {c} already supersedes {b}, a loop.", reply)
        count = self.ctx.store.get_record(a)["sighting_count"]
        self.assertIn("a record cannot supersede itself", self.record(A1, supersedes=a))
        self.assertIsNone(self.ctx.store.get_record(a)["supersedes"])
        self.assertEqual(self.ctx.store.get_record(a)["sighting_count"], count)      # and it is not a sighting of it

    def test_a_record_changed_while_the_write_waited_is_said_so_and_never_called_a_loop(self):
        """The last reason the link is not set is the records changing between the look and the write: another write
        of the same session set the record's link first. It was told as a loop, the reason that came last before
        the loop was looked for first."""
        a = record_id(self.record(A1))
        b = record_id(self.record(FAR))
        c = record_id(self.record(SIBLING))
        real = Store.set_supersedes

        def another_write_meanwhile(store, entry_id, replaces, **kwargs):
            real(store, entry_id, c, **kwargs)                 # the same session links it to c first
            return real(store, entry_id, replaces, **kwargs)

        with mock.patch.object(Store, "set_supersedes", another_write_meanwhile):
            reply = self.record(FAR, supersedes=a)
        self.assertIn("The link was not set: the records changed while this write waited; read the record back to "
                      "see how it stands.", reply)
        self.assertNotIn("a loop", reply)
        self.assertEqual(self.ctx.store.get_record(b)["supersedes"], c)

    def test_nearly_the_same_text_naming_a_record_is_written_not_linked(self):
        """Only the very same text is the repeat that sets the link. A text one word off that names a record is a
        correction: it is written with the link, and the earlier record it reads like is left as it was."""
        a = record_id(self.record(A1))
        b = record_id(self.record(A2))
        reply = self.record(A2 + " today", supersedes=a)
        self.assertNotIn("already in the store", reply)
        c = record_id(reply)
        self.assertIn(f"{a} is now superseded by {c}", reply)
        self.assertEqual(self.ctx.store.get_record(c)["supersedes"], a)
        earlier = self.ctx.store.get_record(b)
        self.assertEqual((earlier["sighting_count"], earlier["supersedes"]), (1, None))

    def test_a_record_the_rule_names_is_not_named_again(self):
        """A record the link rule names as updated or challenged in the same reply gets no nearest line too."""
        a = record_id(self.record("The nightly backup copies the store at 2am to the second disk"))
        reply = self.record("The nightly backup now copies the store at 4am to the second disk")
        self.assertIn(f" updates {a} (proposed by rule", reply)
        self.assertNotIn(f"nearest existing record: {a}", reply)

    def test_the_floor_and_the_bar(self):
        store = self.ctx.store
        a = record_id(self.record(A1))
        self.assertEqual(nearest_below_bar(store, A2).record_id, a)                          # 0.80: in the band
        self.assertIsNone(nearest_below_bar(store, A2, floor=0.81))                         # below a higher floor
        self.assertIsNone(nearest_below_bar(store, A1 + " for the gateway"))                # 0.92: at the bar, a repeat
        self.assertIsNone(nearest_below_bar(store, A2, exclude=(a,)))


class SupersedeOnceStoreTests(unittest.TestCase):
    """The store's own rules for the link set after the fact, whatever its caller checked first."""

    def test_once_on_the_writers_own_record_never_a_loop(self):
        store = make_ctx().store
        first, second, third = (store.insert_record(kind="fact", text=text, text_norm=text.lower(), source="stated",
                                                    session=session)
                                for text, session in (("first", "s_one"), ("second", "s_one"), ("third", "s_two")))
        self.assertFalse(store.set_supersedes(third, first, session="s_one"))    # another session's record
        self.assertFalse(store.set_supersedes(second, second, session="s_one"))  # itself
        self.assertFalse(store.set_supersedes(second, first, session=None))      # no session to own it
        self.assertFalse(store.set_supersedes(second, "r_0000000000", session="s_one"))  # nothing to supersede
        self.assertTrue(store.set_supersedes(second, first, session="s_one"))
        self.assertFalse(store.set_supersedes(second, third, session="s_one"))   # set once, and it stays
        self.assertEqual(store.get_record(second)["supersedes"], first)
        self.assertFalse(store.set_supersedes(first, second, session="s_one"))   # a loop of two
        self.assertIsNone(store.get_record(first)["supersedes"])
        self.assertIsNone(store.get_record(third)["supersedes"])


if __name__ == "__main__":
    unittest.main()
