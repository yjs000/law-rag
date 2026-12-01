"""Question time policy within a 300-second hosting/request ceiling.

Reserve time for canonical verification and cleanup; a lease outlives all work.
Model count, provider RPM, and embedding/indexing budgets remain independent.
"""

EXECUTION_TIMEOUT_SECONDS = 290
GENERATION_TIMEOUT_SECONDS = 275
VALIDATION_RESERVE_SECONDS = 10
TRANSPORT_TIMEOUT_SECONDS = 295
ADMISSION_TIMEOUT_SECONDS = 295
QUESTION_LEASE_SECONDS = 330
