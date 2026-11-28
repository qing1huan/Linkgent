import unittest
from examples.evidence import confirmed_receipt, proven_direction


class RealEvidence(unittest.TestCase):
    def test_subscription_confirmation_is_bound_to_exact_import(self):
        match = dict(handoffId="h", digest="d", snapshotSha="s")
        event = {"data": match}
        human = dict(match, personalSubscription=True, clientVersion="1.2")
        self.assertIs(confirmed_receipt(human, [event]), event)
        for changed in ({"digest": "other"}, {"personalSubscription": False}, {"clientVersion": ""}):
            self.assertIsNone(confirmed_receipt(dict(human, **changed), [event]))

    def test_order_scope_and_direction_are_required(self):
        def event(seq, kind, **data):
            return dict(seq=seq, kind=kind, data=data)

        hand = event(4, "handoff_exported", handoffId="h", sourceRunId="native")
        back = event(5, "handoff_imported", handoffId="h", snapshotSha="frozen", action="verify")
        early = event(3, "checkpoint", runId="native")
        self.assertTrue(proven_direction("codex-first", [hand, back], back, {"native"}, [early]))
        self.assertFalse(proven_direction("antigravity-first", [hand, back], back, {"native"}, [early]))
        back["data"]["action"] = "resume"
        resume = event(6, "native_session", runId="next", startingSnapshotSha="frozen")
        edited = event(7, "checkpoint", runId="next")
        self.assertTrue(
            proven_direction("antigravity-first", [hand, back, resume], back, {"next"}, [edited])
        )
        resume["data"]["startingSnapshotSha"] = "other"
        self.assertFalse(
            proven_direction("antigravity-first", [hand, back, resume], back, {"next"}, [edited])
        )
