# Patches against Audiveris

These patches modify Audiveris and are therefore licensed under the
[GNU AGPL-3.0](https://github.com/Audiveris/audiveris/blob/master/LICENSE), like
Audiveris itself — not under this repository's MIT license.

Applied by `omr/build-patched-audiveris.sh`, which builds them into a separate
`Audiveris-patched.app` and leaves the stock install alone.

## 0001-wedge-null-timeoffset.patch

Against Audiveris 5.11.0. Stops the MusicXML exporter from discarding a whole
measure when one of its hairpins cannot be placed in time.

Measured on 8 pages of a Korngold string quartet score at 600 DPI: 17 measures
lost before, 0 after; the four parts went from 135/138/135/131 measures to
139/139/139/139.

---

## Draft upstream report

Not filed. Submit it at <https://github.com/Audiveris/audiveris/issues> if you want
to — it is written to stand on its own.

**Title:** MusicXML export silently drops entire measures when a wedge has no time offset

**Body:**

### What happens

Transcribing a dense multi-part score, the exported MusicXML is missing whole
measures, and different parts are missing different ones. The parts therefore end
up with different measure counts (e.g. 135 / 138 / 135 / 131 for a string quartet
movement), which breaks any consumer that reads parts positionally —
OpenSheetMusicDisplay, for instance, walks each part's measure list by index and
stops at the shortest part, so the score is also truncated.

The measures are present and consistent in the `.omr`. Reading `sheet#N.xml` shows
every system with the same measure count in every part:

```
system1: stacks=6  measures per part = [6, 6, 6, 6]
system2: stacks=5  measures per part = [5, 5, 5, 5]
system3: stacks=5  measures per part = [5, 5, 5, 5]
```

So this is an export-stage loss, not a recognition failure.

### Why

`PartwiseBuilder.WedgeIterators` (app/src/main/java/org/audiveris/omr/score/PartwiseBuilder.java)
collects a measure's wedges and sorts them by time offset:

```java
events.add(new TimedWedge(wedge, side, refNote, chord.getTimeOffset()));
...
int cmp = w1.timeOffset.compareTo(w2.timeOffset);
```

`AbstractChordInter.getTimeOffset()` returns null when the measure's rhythm could
not be resolved — the same measures that log `MeasureStack#N no correct rhythm`.
The comparator then throws:

```
java.lang.NullPointerException: Cannot invoke
  "org.audiveris.omr.math.Rational.compareTo(org.audiveris.omr.math.Rational)"
  because "w1.timeOffset" is null
    at PartwiseBuilder$WedgeIterators.lambda$new$0(PartwiseBuilder.java:3722)
```

`WedgeIterators` is constructed at the top of `processMeasure`, before any note is
written, and `processMeasure`'s handler responds to any exception by removing the
measure that was being built:

```java
} catch (Exception ex) {
    logger.warn("Error visiting {} in {}", measure, current.page, ex);
    if (current.pmMeasure != null) {
        current.pmPart.getMeasure().remove(current.pmMeasure);
    }
}
```

So a single unplaceable hairpin costs every note in its bar. Each loss is logged as
`Error visiting Measure{#2P3} in {Page#1.1}`, but the message does not say the
measure was dropped, and the export otherwise reports success.

### Suggested fix

A wedge whose chord has no time offset has no position to be written at, so drop
the wedge rather than the measure:

```java
if ((chord != null) && (chord.getMeasure() == measure)) {
    final Rational timeOffset = chord.getTimeOffset();

    if (timeOffset == null) {
        logger.debug("No time offset for {} on {} side of {}", chord, side, wedge);
        continue;
    }

    AbstractNoteInter refNote = (AbstractNoteInter) chord.getNotes().get(0);
    events.add(new TimedWedge(wedge, side, refNote, timeOffset));
}
```

This also makes the `event.timeOffset.compareTo(...)` in `push()` safe, since no
null offset can reach the list.

Separately, it may be worth reconsidering whether `processMeasure` should discard a
measure on any exception at all: dropping the bar loses far more than whatever the
failing feature contributed, and it does so without an explicit warning that
content was removed.

### Environment

Audiveris 5.11.0 (official macOS arm64 build), macOS 15.5. Input was a 600 DPI
render of a scanned score with frequent meter changes; the affected measures were
all ones whose rhythm Audiveris could not resolve.
