# Measured label accuracy

How often does tokensplit put a model call in the bucket a careful reviewer would? Measured once,
before launch, on one real Isomux office (December 2026). Only counts and percentages are recorded
here; no transcript content is in this repository.

## Method

- **Window:** 14 days of one office, `--scope mine`, 21,161 labeled model calls.
- **Sample:** stratified by tokensplit's call label, so every label's precision is measured on enough
  calls: 40 work, 40 coordination, 40 monitoring, 20 mixed, and every stall (13) and waste (1) call in
  the window. 154 calls in all.
- **Review:** blind. Each call was shown as a card (who started the turn, the start of the turn's
  prompt, the call's tool calls and clipped results, the three calls before it) without tokensplit's
  label. A reviewer (an AI agent, offline, not part of the product) picked a bucket from the
  README's bucket definitions, with a confidence and a short generic pattern. Two reviewers each took
  half of the cards; no card was reviewed twice.
- **Precision** for a label = calls with that label that the reviewer put in the same bucket.
- **Overall accuracy** weights each label's precision by how common the label is in the window.

## Results

| Label | Calls in window | Sampled | Reviewer agrees | Precision | 95% interval |
|---|---:|---:|---:|---:|---:|
| work | 17,074 | 40 | 38 | 95% | 83–99% |
| coordination | 2,732 | 40 | 38 | 95% | 83–99% |
| mixed (half/half) | 1,054 | 20 | 7 | 35% | 18–57% |
| monitoring | 287 | 40 | 24 | 60% | 45–74% |
| stall | 13 | 13 | 13 | 100% (all low confidence) | 77–100% |
| waste | 1 | 1 | 0 | (1 call, no conclusion) | – |

**Overall: about 91% of calls get the bucket a reviewer would give them** (91.5%, weighted by label
frequency). Work and coordination, which together carry most of the spend, are right 95% of the time.

## Top disagreement patterns

1. **Monitoring that is really work (14 of 40 monitoring calls).** 11 are shell commands that check
   usage or context *and* do project work in the same command; the usage check wins. 3 are status
   summaries in reminder or system turns about work started earlier. Across the whole window, 50 of 149
   monitoring shell commands also do project work. Fix tracked in #30.
2. **Mixed that is really coordination (6 of 20 mixed calls).** A message to an agent sent as a heredoc
   counts as half work when its text mentions git, tests or other tools. Across the window, 236 of 1,114
   mixed shell commands are mixed only because of words in a message body. Fix tracked in #31.
3. **Mixed that is really work (7 of 20 mixed calls).** A substantial work command with one short office
   API call (a status post or a reminder) is split half/half. Tracked in #32.

Stall (13 calls) and waste (1 call) are too rare in this window to judge; the waste rules are lower
bounds by design.

## After the fixes for #30 and #31

The two fixable patterns were fixed (heredoc message text is no longer a work signal, while a script
fed to an interpreter such as `bash <<EOF` still counts as commands; a usage check inside a command that
does project work is work). Over a 14-day window, of about 16,000 shell commands exactly 234 of 1,136
mixed moved to coordination and 49 of 149 monitoring moved to work; nothing else changed.

The original sample was deleted after the first review, so the two affected labels were re-measured
on a fresh blind sample drawn under the new rules: 40 monitoring and 40 mixed calls, same brief and card
format, two new reviewer agents. One difference: tool inputs on the cards were clipped at 1,500
characters instead of 500, because the shorter clip hid the very usage checks the fix is about.

| Label | Before (#26) | After | 95% interval (after) |
|---|---:|---:|---:|
| monitoring | 24 / 40 = 60% | 35 / 40 = 87.5% | 74–95% |
| mixed (half/half) | 7 / 20 = 35% | 29 / 40 = 72.5% | 57–84% |

With the other labels' precision unchanged, **overall accuracy goes from about 91% to about 94%**
(weighted by label frequency in the new window, 21,317 calls). Most remaining mixed disagreements are
calls a reviewer sees as pure coordination (8 of 40).

**Tried and dropped (#32):** splitting a mixed call by the share of its command text that is office API
calls (bounded 10–90%) instead of half/half. On the 10 re-reviewed mixed calls that reviewers judged
clearly one way, it was no closer to them (average gap 0.53 vs 0.50), so mixed calls stay half/half.

## Limits of this measurement

Small samples: with 40 calls per label, a precision of 95% could be anywhere from about 83% to 99%, and 60% from about 45% to 74% (95% Wilson intervals in the table). One office, one 14-day window, one reviewer per call, and the reviewer is an AI agent applying the
README definitions. Treat the percentages as a rough guide, and re-run the review after #30 to #32.
