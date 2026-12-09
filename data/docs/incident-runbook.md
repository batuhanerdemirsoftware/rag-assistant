# Production Incident Runbook

How the engineering team at Larkspur Robotics (fictional) handles incidents in the
fleet-control platform. Engineering only.

## Being on call

The on-call engineer acknowledges a page within 10 minutes. If a page is not
acknowledged within 10 minutes, it escalates to the secondary on-call engineer. On-call
shifts run for one week, from Monday 09:00 to the next Monday 09:00.

## Severity levels

A severity 1 incident means robots at a customer site have stopped. Severity 1 incidents
are reported on the status page within 30 minutes. A severity 2 incident means degraded
performance without stopped robots.

## Rollback

Roll back a failed release with the deploy tool's rollback command. A rollback does not
need a second approval during a severity 1 incident.
