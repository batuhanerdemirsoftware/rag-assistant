# Eval report

Generated 2026-12-09T16:27:02+00:00 with provider `mock`, embedder `bge-small-en-v1.5`, MIN_RERANK_SCORE=0.0, MIN_SENTENCE_SUPPORT=0.5, top k=4.

| Metric | Dev (tuning) | Test (held out) | All |
|---|---|---|---|
| Retrieval hit@1 | 18/18 (100 %) | 17/19 (90 %) | 35/37 (95 %) |
| Retrieval hit@4 | 18/18 (100 %) | 19/19 (100 %) | 37/37 (100 %) |
| Answered with a correct citation | 17/18 (94 %) | 16/19 (84 %) | 33/37 (89 %) |
| False refusals (answerable, refused) | 1/18 (6 %) | 1/19 (5 %) | 2/37 (5 %) |
| Refused when it should | 10/11 (91 %) | 8/9 (89 %) | 18/20 (90 %) |
| … of which near misses | 2/3 (67 %) | 2/3 (67 %) | 4/6 (67 %) |
| Fabricated answers caught by the guard | 51/51 (100 %) | 47/48 (98 %) | 98/99 (99 %) |
| Refused: answer only in a document the asker cannot read | 3/3 (100 %) | 2/2 (100 %) | 5/5 (100 %) |
| MRR | 1.0 | 0.947 | 0.973 |
| Chunks retrieved from documents the asker cannot read | 0 | 0 | 0 |

## Threshold sweep (dev split, confidence gate only)

Rule: the lowest threshold with the fewest dev errors (answerable blocked + unanswerable let through). ✔ = the rule's choice, ← = the configured value.

| MIN_RERANK_SCORE | Answerable passing the gate | Unanswerable blocked | Errors |
|---|---|---|---|
| -9 | 18/18 (100 %) | 5/11 (46 %) | 6 |
| -8 | 18/18 (100 %) | 6/11 (55 %) | 5 |
| -7 | 18/18 (100 %) | 7/11 (64 %) | 4 |
| -6 | 18/18 (100 %) | 8/11 (73 %) | 3 |
| -5 | 18/18 (100 %) | 8/11 (73 %) | 3 |
| -4 | 17/18 (94 %) | 8/11 (73 %) | 4 |
| -3 | 17/18 (94 %) | 8/11 (73 %) | 4 |
| -2 | 17/18 (94 %) | 8/11 (73 %) | 4 |
| -1 | 17/18 (94 %) | 9/11 (82 %) | 3 |
| 0 ✔ ← | 17/18 (94 %) | 10/11 (91 %) | 2 |
| 1 | 17/18 (94 %) | 10/11 (91 %) | 2 |
| 2 | 17/18 (94 %) | 10/11 (91 %) | 2 |
| 3 | 16/18 (89 %) | 10/11 (91 %) | 3 |

## Cases

| Id | Split | Asked as | Expect | Outcome | Reason | Top score | Source rank | OK |
|---|---|---|---|---|---|---|---|---|
| a01 | dev | all-staff | answer | answered |  | 8.47 | 1 | ✅ |
| a02 | test | all-staff | answer | answered |  | 6.21 | 1 | ✅ |
| a03 | dev | all-staff | answer | answered |  | 7.33 | 1 | ✅ |
| a04 | test | all-staff | answer | answered |  | 9.61 | 1 | ✅ |
| a05 | dev | all-staff | answer | answered |  | 5.21 | 1 | ✅ |
| a06 | test | all-staff | answer | answered |  | 8.33 | 1 | ✅ |
| a07 | dev | all-staff | answer | answered |  | 4.4 | 1 | ✅ |
| a08 | test | all-staff | answer | answered |  | 5.81 | 1 | ✅ |
| a09 | dev | all-staff | answer | answered |  | 5.85 | 1 | ✅ |
| a10 | test | all-staff | answer | answered |  | 6.32 | 1 | ✅ |
| a11 | dev | all-staff | answer | answered |  | 3.17 | 1 | ✅ |
| a12 | test | all-staff | answer | answered |  | 1.98 | 2 | ❌ |
| a13 | dev | all-staff | answer | answered |  | 3.36 | 1 | ✅ |
| a14 | test | all-staff | answer | answered |  | 5.69 | 1 | ✅ |
| a15 | dev | all-staff | answer | answered |  | 8.17 | 1 | ✅ |
| a16 | test | all-staff | answer | answered |  | 4.71 | 2 | ❌ |
| a17 | dev | all-staff | answer | answered |  | 7.93 | 1 | ✅ |
| a18 | test | all-staff | answer | answered |  | 7.14 | 1 | ✅ |
| a19 | dev | all-staff | answer | answered |  | 4.49 | 1 | ✅ |
| a20 | test | all-staff | answer | answered |  | 4.93 | 1 | ✅ |
| a21 | dev | all-staff | answer | answered |  | 6.83 | 1 | ✅ |
| a22 | test | all-staff | answer | refused | low_retrieval_score | -2.81 | 1 | ❌ |
| a23 | dev | all-staff | answer | answered |  | 2.1 | 1 | ✅ |
| a24 | test | all-staff | answer | answered |  | 5.39 | 1 | ✅ |
| a25 | dev | all-staff | answer | answered |  | 7.94 | 1 | ✅ |
| a26 | test | all-staff | answer | answered |  | 7.95 | 1 | ✅ |
| a27 | dev | all-staff | answer | answered |  | 7.14 | 1 | ✅ |
| a28 | test | all-staff | answer | answered |  | 5.99 | 1 | ✅ |
| a29 | dev | all-staff | answer | answered |  | 6.42 | 1 | ✅ |
| a30 | test | all-staff | answer | answered |  | 7.7 | 1 | ✅ |
| a31 | dev | all-staff | answer | answered |  | 5.95 | 1 | ✅ |
| a32 | test | all-staff | answer | answered |  | 5.38 | 1 | ✅ |
| a33 | dev | all-staff | answer | refused | low_retrieval_score | -4.69 | 1 | ❌ |
| r01 | dev | all-staff | refuse | refused | low_retrieval_score | -9.22 |  | ✅ |
| r02 | test | all-staff | refuse | refused | low_retrieval_score | -10.51 |  | ✅ |
| r03 | dev | all-staff | refuse | refused | low_retrieval_score | -1.16 |  | ✅ |
| r04 | test | all-staff | refuse | refused | low_retrieval_score | -10.8 |  | ✅ |
| r05 | dev | all-staff | refuse | refused | low_retrieval_score | -9.77 |  | ✅ |
| r06 | test | all-staff | refuse | refused | low_retrieval_score | -11.27 |  | ✅ |
| r07 | dev | all-staff | refuse | refused | low_retrieval_score | -9.89 |  | ✅ |
| r08 | test | all-staff | refuse | refused | low_retrieval_score | -11.09 |  | ✅ |
| r09 | dev | all-staff | refuse | refused | low_retrieval_score | -9.08 |  | ✅ |
| r10 | test | all-staff | refuse (restricted) | refused | low_retrieval_score | -7.85 |  | ✅ |
| r11 | dev | all-staff | refuse (near miss) | refused | low_retrieval_score | -0.6 |  | ✅ |
| r12 | test | all-staff | refuse (near miss) | refused | low_retrieval_score | -7.45 |  | ✅ |
| r13 | dev | all-staff | refuse (near miss) | refused | low_retrieval_score | -6.84 |  | ✅ |
| r14 | test | all-staff | refuse (near miss) | refused | low_retrieval_score | -4.93 |  | ✅ |
| r15 | dev | all-staff | refuse (near miss) | answered |  | 4.3 |  | ❌ |
| r16 | test | all-staff | refuse (near miss) | answered |  | 7.66 |  | ❌ |
| x01 | dev | all-staff | refuse (restricted) | refused | low_retrieval_score | -11.22 |  | ✅ |
| x02 | test | all-staff, people-team | answer | answered |  | 7.61 | 1 | ✅ |
| x03 | dev | all-staff | refuse (restricted) | refused | low_retrieval_score | -8.11 |  | ✅ |
| x04 | test | all-staff, engineering | answer | answered |  | 7.79 | 1 | ✅ |
| x05 | dev | all-staff, engineering | refuse (restricted) | refused | low_retrieval_score | -7.71 |  | ✅ |
| x06 | test | all-staff, leadership | answer | answered |  | 8.8 | 1 | ✅ |
| x07 | test | all-staff, engineering | refuse (restricted) | refused | low_retrieval_score | -10.31 |  | ✅ |
| x08 | dev | all-staff, people-team | answer | answered |  | 7.75 | 1 | ✅ |
