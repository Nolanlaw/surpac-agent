----------------------- MODULE surpac_commit_protocol -----------------------
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS MaxGeneration, Writers

VARIABLES runs, owner, deleteHandle, current, history
vars == <<runs, owner, deleteHandle, current, history>>

Generations == 1..MaxGeneration
ReconcilerIDs == 1..2
Active == {"PREPARED", "DISPATCHING", "NATIVE_RETURNED", "VERIFYING", "OUTCOME_UNKNOWN"}
Terminal == {"COMMITTED", "NOT_SUBMITTED", "QUARANTINED"}
NoHandle == [reconciler |-> 0, openedOwner |-> 0]

Init ==
    /\ runs = [w \in Writers |-> [phase |-> "IDLE", expected |-> 0,
                                  sent |-> FALSE, paused |-> FALSE,
                                  evidence |-> FALSE, bytes |-> 0]]
    /\ owner = 0
    /\ deleteHandle = NoHandle
    /\ current = 0
    /\ history = <<>>

Prepare(w) ==
    /\ owner = 0
    /\ current < MaxGeneration
    /\ runs[w].phase = "IDLE"
    /\ owner' = w
    /\ runs' = [runs EXCEPT ![w].phase = "PREPARED", ![w].expected = current]
    /\ UNCHANGED <<deleteHandle, current, history>>

MarkDispatch(w) ==
    /\ owner = w
    /\ runs[w].phase = "PREPARED"
    /\ runs' = [runs EXCEPT ![w].phase = "DISPATCHING"]
    /\ UNCHANGED <<owner, deleteHandle, current, history>>

Send(w) ==
    /\ owner = w
    /\ runs[w].phase = "DISPATCHING"
    /\ ~runs[w].sent
    /\ runs' = [runs EXCEPT ![w].sent = TRUE, ![w].bytes = 1]
    /\ UNCHANGED <<owner, deleteHandle, current, history>>

NativeReturn(w) ==
    /\ owner = w
    /\ runs[w].phase = "DISPATCHING"
    /\ runs[w].sent
    /\ ~runs[w].paused
    /\ runs' = [runs EXCEPT ![w].phase = "NATIVE_RETURNED"]
    /\ UNCHANGED <<owner, deleteHandle, current, history>>

Verify(w) ==
    /\ owner = w
    /\ runs[w].phase = "NATIVE_RETURNED"
    /\ runs' = [runs EXCEPT ![w].phase = "VERIFYING"]
    /\ UNCHANGED <<owner, deleteHandle, current, history>>

\* expected and proposed model caller-supplied CAS operands. An attempt
\* with a stale base or an unprepared successor has no publishing transition.
Publish(w, expected, proposed) ==
    /\ owner = w
    /\ runs[w].phase = "VERIFYING"
    /\ expected = runs[w].expected
    /\ expected = current
    /\ proposed = expected + 1
    /\ proposed \in Generations
    /\ current' = proposed
    /\ history' = Append(history, [writer |-> w, base |-> expected,
                                   generation |-> proposed, bytes |-> runs[w].bytes])
    /\ runs' = [runs EXCEPT ![w].phase = "COMMITTED"]
    /\ UNCHANGED <<owner, deleteHandle>>

Pause(w) ==
    /\ owner = w
    /\ runs[w].phase = "DISPATCHING"
    /\ runs[w].sent
    /\ ~runs[w].paused
    /\ runs' = [runs EXCEPT ![w].paused = TRUE]
    /\ UNCHANGED <<owner, deleteHandle, current, history>>

Resume(w) ==
    /\ owner = w
    /\ runs[w].phase = "DISPATCHING"
    /\ runs[w].paused
    /\ runs' = [runs EXCEPT ![w].paused = FALSE]
    /\ UNCHANGED <<owner, deleteHandle, current, history>>

Crash(w) ==
    /\ owner = w
    /\ runs[w].phase \in Active \ {"OUTCOME_UNKNOWN"}
    /\ runs' = [runs EXCEPT ![w].phase =
                    IF @ = "PREPARED" THEN "NOT_SUBMITTED" ELSE "OUTCOME_UNKNOWN"]
    /\ UNCHANGED <<owner, deleteHandle, current, history>>

EvidenceArrives(w) ==
    /\ runs[w].phase = "OUTCOME_UNKNOWN"
    /\ ~runs[w].evidence
    /\ runs' = [runs EXCEPT ![w].evidence = TRUE]
    /\ UNCHANGED <<owner, deleteHandle, current, history>>

\* Reconciliation can fence an uncertain generation once evidence establishes
\* isolation. It never authorizes a second Send for the original command.
FenceUnknown(w) ==
    /\ owner = w
    /\ runs[w].phase = "OUTCOME_UNKNOWN"
    /\ runs[w].evidence
    /\ runs' = [runs EXCEPT ![w].phase = "QUARANTINED"]
    /\ UNCHANGED <<owner, deleteHandle, current, history>>

\* A suspended native process resuming against its old private copy writes
\* only that worker's bytes. Published copies are represented in history.
LatePrivateWrite(w) ==
    /\ runs[w].phase = "QUARANTINED"
    /\ runs[w].paused
    /\ runs' = [runs EXCEPT ![w].bytes = 1 - @]
    /\ UNCHANGED <<owner, deleteHandle, current, history>>

OpenDeleteHandle(r, expectedOwner) ==
    /\ deleteHandle = NoHandle
    /\ owner = expectedOwner
    /\ runs[expectedOwner].phase \in Terminal
    /\ deleteHandle' = [reconciler |-> r, openedOwner |-> owner]
    /\ UNCHANGED <<runs, owner, current, history>>

\* Windows excludes replacement until this handle is closed. The disposition
\* acts on the opened object, and the path becomes free after handle close.
DeleteThroughHandle(r) ==
    /\ deleteHandle.reconciler = r
    /\ owner = deleteHandle.openedOwner
    /\ owner' = 0
    /\ deleteHandle' = NoHandle
    /\ UNCHANGED <<runs, current, history>>

CloseWithoutDelete(r) ==
    /\ deleteHandle.reconciler = r
    /\ deleteHandle' = NoHandle
    /\ UNCHANGED <<runs, owner, current, history>>

Next ==
    \/ \E w \in Writers :
           Prepare(w) \/ MarkDispatch(w) \/ Send(w) \/ NativeReturn(w) \/ Verify(w)
           \/ Pause(w) \/ Resume(w) \/ Crash(w) \/ EvidenceArrives(w)
           \/ FenceUnknown(w) \/ LatePrivateWrite(w)
    \/ \E w \in Writers, base \in 0..MaxGeneration, g \in Generations : Publish(w, base, g)
    \/ \E r \in ReconcilerIDs, w \in Writers : OpenDeleteHandle(r, w)
    \/ \E r \in ReconcilerIDs : DeleteThroughHandle(r) \/ CloseWithoutDelete(r)

TypeOK ==
    /\ runs \in [Writers ->
          [phase : Active \cup Terminal \cup {"IDLE"}, expected : 0..MaxGeneration,
           sent : BOOLEAN, paused : BOOLEAN, evidence : BOOLEAN, bytes : 0..1]]
    /\ owner \in Writers \cup {0}
    /\ deleteHandle \in [reconciler : ReconcilerIDs \cup {0}, openedOwner : Writers \cup {0}]
    /\ current \in 0..MaxGeneration
    /\ history \in Seq([writer : Writers, base : 0..MaxGeneration, generation : Generations, bytes : 0..1])

SingleWriter ==
    /\ Cardinality({w \in Writers : runs[w].phase \in Active}) <= 1
    /\ \A w \in Writers : (runs[w].phase \in Active) => owner = w
    /\ \A w \in Writers : runs[w].sent => runs[w].phase \notin {"IDLE", "PREPARED", "NOT_SUBMITTED"}

LockOwnerFenced ==
    deleteHandle # NoHandle =>
        /\ deleteHandle.reconciler \in ReconcilerIDs
        /\ owner = deleteHandle.openedOwner
        /\ owner \in Writers
        /\ runs[owner].phase \in Terminal

GenerationCAS ==
    /\ current = Len(history)
    /\ \A index \in 1..Len(history) :
           LET item == history[index] IN
           /\ item.base = index - 1
           /\ item.generation = index
           /\ runs[item.writer].expected = item.base
           /\ runs[item.writer].phase = "COMMITTED"
           /\ runs[item.writer].bytes = item.bytes

\* Liveness assumes usable isolation/exit evidence eventually arrives and an
\* enabled reconciler is eventually scheduled. An unresponsive native process
\* without evidence can leave the operation OUTCOME_UNKNOWN indefinitely.
RecoveryAssumptions ==
    \A w \in Writers : WF_vars(EvidenceArrives(w)) /\ WF_vars(FenceUnknown(w))

UnknownEventuallyFenced ==
    \A w \in Writers : (runs[w].phase = "OUTCOME_UNKNOWN") ~> (runs[w].phase = "QUARANTINED")

Spec == Init /\ [][Next]_vars /\ RecoveryAssumptions
=============================================================================
