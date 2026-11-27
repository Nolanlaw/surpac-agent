----------------------- MODULE surpac_full_protocol -----------------------
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS Operations, MaxGeneration
VARIABLES runs, owner, deleteHandle, current, history, frozen, slot, dirtyEpochs
vars == <<runs, owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

Generations == 1..MaxGeneration
Hosts == 1..2
Reconcilers == 1..2
Epochs == 1..Cardinality(Operations)
EmptyBytes == <<0, "empty">>
Payloads == (Operations \X {"native", "late"}) \cup {EmptyBytes}
NoHandle == [reconciler |-> 0, openedOwner |-> 0]
Active == {"QUEUED", "DISPATCHING", "RECEIPT_PERSISTED", "VERIFIED",
           "PUBLISH_FAILED", "PUBLISHED", "CANCEL_REQUESTED", "OUTCOME_UNKNOWN"}
Terminal == {"COMMITTED", "CANCELLED_CONFIRMED", "NOT_SUBMITTED", "QUARANTINED"}
Faults == {"ENOSPC", "EACCES"}
StorageStates == Faults \cup {"NONE", "RECOVERED"}

\* Terminal runs can be read and handed off, but cannot crash, dispatch, or
\* retry a publish. Drop only the transient flags those actions would read.
SetTerminal(w, final) ==
    [runs EXCEPT ![w].phase = final, ![w].crashed = FALSE,
                 ![w].evidence = FALSE, ![w].ioFault = "NONE"]

Init ==
    /\ runs = [w \in Operations |-> [phase |-> "IDLE", base |-> 0,
                 host |-> 1, sent |-> 0, receipt |-> FALSE, evidence |-> FALSE,
                 crashed |-> FALSE, ioFault |-> "NONE", privateBytes |-> EmptyBytes]]
    /\ owner = 0
    /\ deleteHandle = NoHandle
    /\ current = 0
    /\ history = <<>>
    /\ frozen = [g \in Generations |-> EmptyBytes]
    /\ slot = [epoch |-> 0, state |-> "EMPTY"]
    /\ dirtyEpochs = {}

Acquire(w) ==
    /\ owner = 0
    /\ current < MaxGeneration
    /\ runs[w].phase = "IDLE"
    /\ slot.state \in {"EMPTY", "CLEAN", "RETIRED"}
    /\ owner' = w
    /\ slot' = [epoch |-> IF slot.state = "CLEAN" THEN slot.epoch ELSE slot.epoch + 1,
                 state |-> "LEASED_CLEAN"]
    /\ runs' = [runs EXCEPT ![w].phase = "QUEUED", ![w].base = current]
    /\ UNCHANGED <<deleteHandle, current, history, frozen, dirtyEpochs>>

MarkDispatch(w) ==
    /\ owner = w
    /\ runs[w].phase = "QUEUED"
    /\ runs' = [runs EXCEPT ![w].phase = "DISPATCHING"]
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

Send(w) ==
    /\ owner = w
    /\ runs[w].phase = "DISPATCHING"
    /\ slot.state = "LEASED_CLEAN"
    /\ runs' = [runs EXCEPT ![w].sent = @ + 1, ![w].privateBytes = <<w, "native">>]
    /\ slot' = [slot EXCEPT !.state = "LEASED_DIRTY"]
    /\ dirtyEpochs' = dirtyEpochs \cup {slot.epoch}
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen>>

PersistReceipt(w) ==
    /\ owner = w
    /\ runs[w].phase = "DISPATCHING"
    /\ runs[w].sent = 1
    /\ runs' = [runs EXCEPT ![w].phase = "RECEIPT_PERSISTED", ![w].receipt = TRUE]
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

Verify(w) ==
    /\ owner = w
    /\ runs[w].phase = "RECEIPT_PERSISTED"
    /\ runs' = [runs EXCEPT ![w].phase = "VERIFIED"]
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

FailPublish(w, fault) ==
    /\ owner = w
    /\ runs[w].phase = "VERIFIED"
    /\ runs[w].ioFault = "NONE"
    /\ runs' = [runs EXCEPT ![w].phase = "PUBLISH_FAILED", ![w].ioFault = fault]
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

RecoverStorage(w) ==
    /\ owner = w
    /\ runs[w].phase = "PUBLISH_FAILED"
    /\ runs' = [runs EXCEPT ![w].phase = "VERIFIED", ![w].ioFault = "RECOVERED"]
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

Publish(w, expected, proposed) ==
    /\ owner = w
    /\ runs[w].phase = "VERIFIED"
    /\ expected = runs[w].base
    /\ expected = current
    /\ proposed = expected + 1
    /\ proposed \in Generations
    /\ frozen[proposed] = EmptyBytes
    /\ current' = proposed
    /\ frozen' = [frozen EXCEPT ![proposed] = runs[w].privateBytes]
    /\ history' = Append(history, [writer |-> w, base |-> expected, payload |-> runs[w].privateBytes])
    /\ runs' = [runs EXCEPT ![w].phase = "PUBLISHED"]
    /\ UNCHANGED <<owner, deleteHandle, slot, dirtyEpochs>>

Finalize(w) ==
    /\ owner = w
    /\ runs[w].phase = "PUBLISHED"
    /\ runs' = SetTerminal(w, "COMMITTED")
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

Disconnect(w) ==
    /\ owner = w
    /\ runs[w].phase \in Active
    /\ runs[w].host = 1
    /\ runs' = [runs EXCEPT ![w].host = 0]
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

Reconnect(w, host, requested) ==
    /\ runs[w].phase # "IDLE"
    /\ runs[w].host = 0
    /\ host = 2
    /\ requested = w
    /\ runs' = [runs EXCEPT ![w].host = host]
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

CancelBeforeSend(w) ==
    /\ owner = w
    /\ runs[w].host \in Hosts
    \* A live owner can win the race with Send. After a crash, the durable
    \* DISPATCHING marker alone cannot prove that the transport sent nothing.
    /\ runs[w].phase \in {"QUEUED", "DISPATCHING"}
    /\ runs[w].sent = 0
    /\ runs' = SetTerminal(w, "CANCELLED_CONFIRMED")
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

CancelAfterSend(w) ==
    /\ owner = w
    /\ runs[w].host \in Hosts
    /\ runs[w].phase = "DISPATCHING"
    /\ runs[w].sent = 1
    /\ runs' = [runs EXCEPT ![w].phase = "CANCEL_REQUESTED"]
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

CancelUncertain(w) ==
    /\ owner = w
    /\ runs[w].phase = "CANCEL_REQUESTED"
    /\ runs' = [runs EXCEPT ![w].phase = "OUTCOME_UNKNOWN"]
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

Crash(w) ==
    /\ owner = w
    /\ ~runs[w].crashed
    /\ runs[w].phase \in Active \ {"OUTCOME_UNKNOWN", "CANCEL_REQUESTED"}
    /\ runs' = IF runs[w].phase = "QUEUED" THEN SetTerminal(w, "NOT_SUBMITTED")
               ELSE [runs EXCEPT ![w].crashed = TRUE, ![w].phase = "OUTCOME_UNKNOWN",
                                 ![w].evidence = FALSE]
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

EvidenceArrives(w) ==
    /\ owner = w
    /\ runs[w].phase = "OUTCOME_UNKNOWN"
    /\ ~runs[w].evidence
    /\ runs' = [runs EXCEPT ![w].evidence = TRUE]
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

LateReceipt(w) ==
    /\ owner = w
    /\ runs[w].phase \in {"CANCEL_REQUESTED", "OUTCOME_UNKNOWN"}
    /\ runs[w].sent = 1
    /\ ~runs[w].receipt
    /\ runs' = [runs EXCEPT ![w].receipt = TRUE]
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

Published(w) == \E g \in 1..Len(history) : history[g].writer = w

Reconcile(w) ==
    /\ owner = w
    /\ runs[w].host \in Hosts
    /\ runs[w].phase = "OUTCOME_UNKNOWN"
    /\ runs[w].evidence
    /\ runs' = IF Published(w) THEN SetTerminal(w, "COMMITTED")
               ELSE IF runs[w].receipt THEN
                   [runs EXCEPT ![w].phase = "RECEIPT_PERSISTED", ![w].evidence = FALSE]
               ELSE SetTerminal(w, "QUARANTINED")
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

LatePrivateWrite(w) ==
    /\ runs[w].phase = "QUARANTINED"
    /\ runs[w].privateBytes = <<w, "native">>
    /\ runs' = [runs EXCEPT ![w].privateBytes = <<w, "late">>]
    /\ UNCHANGED <<owner, deleteHandle, current, history, frozen, slot, dirtyEpochs>>

OpenDeleteHandle(r, expectedOwner) ==
    /\ deleteHandle = NoHandle
    /\ owner = expectedOwner
    /\ runs[expectedOwner].phase \in Terminal
    /\ deleteHandle' = [reconciler |-> r, openedOwner |-> expectedOwner]
    /\ UNCHANGED <<runs, owner, current, history, frozen, slot, dirtyEpochs>>

DeleteThroughHandle(r) ==
    /\ deleteHandle.reconciler = r
    /\ owner = deleteHandle.openedOwner
    /\ owner' = 0
    /\ deleteHandle' = NoHandle
    /\ slot' = [slot EXCEPT !.state = IF @ = "LEASED_DIRTY" THEN "RETIRED" ELSE "CLEAN"]
    /\ UNCHANGED <<runs, current, history, frozen, dirtyEpochs>>

CloseWithoutDelete(r) ==
    /\ deleteHandle.reconciler = r
    /\ deleteHandle' = NoHandle
    /\ UNCHANGED <<runs, owner, current, history, frozen, slot, dirtyEpochs>>

Next ==
    \/ \E w \in Operations :
          Acquire(w) \/ MarkDispatch(w) \/ Send(w) \/ PersistReceipt(w) \/ Verify(w)
          \/ RecoverStorage(w) \/ Finalize(w) \/ Disconnect(w)
          \/ CancelBeforeSend(w) \/ CancelAfterSend(w) \/ CancelUncertain(w)
          \/ Crash(w) \/ EvidenceArrives(w) \/ LateReceipt(w) \/ Reconcile(w) \/ LatePrivateWrite(w)
    \/ \E w, requested \in Operations, host \in Hosts : Reconnect(w, host, requested)
    \/ \E w \in Operations, fault \in Faults : FailPublish(w, fault)
    \/ \E w \in Operations, base \in 0..MaxGeneration, g \in Generations : Publish(w, base, g)
    \/ \E r \in Reconcilers, w \in Operations : OpenDeleteHandle(r, w)
    \/ \E r \in Reconcilers : DeleteThroughHandle(r) \/ CloseWithoutDelete(r)

TypeOK ==
    /\ runs \in [Operations -> [phase : Active \cup Terminal \cup {"IDLE"},
           base : 0..MaxGeneration, host : Hosts \cup {0}, sent : 0..1,
           receipt : BOOLEAN, evidence : BOOLEAN, crashed : BOOLEAN,
           ioFault : StorageStates, privateBytes : Payloads]]
    /\ owner \in Operations \cup {0}
    /\ deleteHandle \in [reconciler : Reconcilers \cup {0}, openedOwner : Operations \cup {0}]
    /\ current \in 0..MaxGeneration
    /\ history \in Seq([writer : Operations, base : 0..MaxGeneration, payload : Payloads])
    /\ frozen \in [Generations -> Payloads]
    /\ slot \in [epoch : Epochs \cup {0},
           state : {"EMPTY", "CLEAN", "LEASED_CLEAN", "LEASED_DIRTY", "RETIRED"}]
    /\ dirtyEpochs \subseteq Epochs

SingleWriter ==
    /\ Cardinality({w \in Operations : runs[w].phase \in Active}) <= 1
    /\ \A w \in Operations : runs[w].phase \in Active => owner = w

LockOwnerFenced ==
    deleteHandle # NoHandle =>
        /\ deleteHandle.reconciler \in Reconcilers
        /\ owner = deleteHandle.openedOwner
        /\ owner \in Operations
        /\ runs[owner].phase \in Terminal

GenerationCAS ==
    /\ current = Len(history)
    /\ Cardinality({history[g].writer : g \in 1..current}) = current
    /\ \A g \in 1..current :
           LET w == history[g].writer IN
           /\ history[g].base = g - 1
           /\ runs[w].base = g - 1
           /\ runs[w].phase \in {"PUBLISHED", "COMMITTED", "OUTCOME_UNKNOWN"}
           /\ runs[w].receipt
           /\ frozen[g] = history[g].payload
           /\ frozen[g] = <<w, "native">>
    /\ \A g \in Generations : g > current => frozen[g] = EmptyBytes

DispatchAndCancel ==
    \A w \in Operations :
        /\ runs[w].receipt => runs[w].sent = 1
        /\ runs[w].phase \in {"IDLE", "QUEUED", "CANCELLED_CONFIRMED", "NOT_SUBMITTED"}
               => runs[w].sent = 0 /\ ~Published(w)
        /\ runs[w].phase = "CANCEL_REQUESTED" => runs[w].sent = 1 /\ ~Published(w)
        /\ runs[w].phase = "COMMITTED" => Published(w)

PoolOwnership ==
    /\ (owner # 0) <=> (slot.state \in {"LEASED_CLEAN", "LEASED_DIRTY"})
    /\ (slot.epoch = 0) <=> (slot.state = "EMPTY")
    /\ (slot.epoch \in dirtyEpochs) <=> (slot.state \in {"LEASED_DIRTY", "RETIRED"})
    /\ owner \in Operations => (runs[owner].sent = 1) <=> (slot.state = "LEASED_DIRTY")

FrozenHistory == [][
    /\ current' >= current
    /\ \A g \in 1..current : frozen'[g] = frozen[g] /\ history'[g] = history[g]
    /\ (current' = current) => UNCHANGED <<history, frozen>>
    ]_vars

NoReplays == [][
    /\ \A w \in Operations : runs'[w].sent >= runs[w].sent
    /\ \A w \in Operations : runs[w].host # runs'[w].host =>
           /\ current' = current
           /\ \A other \in Operations :
                  runs'[other] = (IF other = w THEN [runs[other] EXCEPT !.host = runs'[w].host]
                                             ELSE runs[other])
    ]_vars

CleanAssignment == [][
    /\ dirtyEpochs \subseteq dirtyEpochs'
    /\ (owner' # 0 /\ owner' # owner) => slot'.epoch \notin dirtyEpochs
    ]_vars

\* Each op is dispatched at most once, can crash once, and can have one storage
\* failure and one host handoff. Fair evidence, reconnection, storage repair
\* and local progress are assumptions. Fair deletion is strong because a
\* competing reconciler can close the handle before deletion is scheduled.
DeleteFor(w) == owner = w /\ \E r \in Reconcilers : DeleteThroughHandle(r)
OpenFor(w) == \E r \in Reconcilers : OpenDeleteHandle(r, w)
PublishFor(w) == Publish(w, runs[w].base, runs[w].base + 1)

RecoveryFairness ==
    \A w \in Operations :
        /\ WF_vars(Reconnect(w, 2, w))
        /\ WF_vars(CancelUncertain(w))
        /\ WF_vars(EvidenceArrives(w))
        /\ WF_vars(Reconcile(w))
        /\ WF_vars(Verify(w))
        /\ WF_vars(RecoverStorage(w))
        /\ WF_vars(PublishFor(w))
        /\ WF_vars(Finalize(w))
        /\ WF_vars(OpenFor(w))
        /\ SF_vars(DeleteFor(w))

ReconnectEventually == \A w \in Operations : (runs[w].host = 0) ~> (runs[w].host = 2)
RecoveryEventually ==
    \A w \in Operations :
        (runs[w].phase \in {"CANCEL_REQUESTED", "OUTCOME_UNKNOWN", "PUBLISH_FAILED", "PUBLISHED"})
            ~> (runs[w].phase \in Terminal)
ReleaseEventually ==
    \A w \in Operations : (owner = w /\ runs[w].phase \in Terminal) ~> (owner # w)

Spec == Init /\ [][Next]_vars /\ RecoveryFairness
===========================================================================
