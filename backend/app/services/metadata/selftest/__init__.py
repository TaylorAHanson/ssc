"""Metadata Manager self-test: prove a deployment writes to Unity Catalog only where it should.

A Super Admin starts it from Sync & admin (``features.metadata_self_test``). It never
changes a setting; it tests the deployment as configured, in four stages:

1. *Gates* (read only): reconcile mode and scope, the governance service principal's
   real grants, the circuit breaker, the last full check, the caller's own access.
2. *Blast radius* (plan only): a report-only check of the test schema's catalog, and
   exactly what enforcement would remove or overwrite there right now.
3. *Write test*: a scratch table created as the caller, edited through the change
   service, applied by a targeted enforce run, read back from Unity Catalog, then
   removed again, unmanaged and dropped.
4. *Independent check*: the SQL the service principal ran during the test, from
   ``system.query.history``, must only touch the enforced schemas.

``runner`` orchestrates, ``checks`` holds the pure analysis, ``uc`` the Unity Catalog
reads, ``model`` the persisted report.
"""
