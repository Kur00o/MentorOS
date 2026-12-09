# Feature availability

The authenticated `GET /api/v1/features/availability` endpoint exposes app-facing feature states only. It does not return integration names, URLs, credentials, or provider metadata.

## Student features

| Feature | Becomes available when |
| --- | --- |
| Attendance | At least one usable attendance record exists (`total_classes > 0`). |
| Academics | At least one valid mark, semester result, or student SGPA exists. |
| Placement | At least one placement profile exists. An empty profile is valid data. |
| Student Success Signal | Attendance, academics, LMS engagement, and placement are all available institution-wide. |

A zero-valued LMS activity record is valid engagement data. A student's individual Success Score is shown only when that student's own attendance, SGPA, LMS activity, and placement profile are all available. Missing pillars are not treated as zero; the score remains unavailable / `insufficient_data`.

## Mentor features

Mentor risk insights become available when at least one supported risk rule has usable source data. Existing alert rows alone do not enable the feature. If risk insights are unavailable, the mentor dashboard and roster keep core mentoring information available while hiding risk metrics, attention queues, and alerts. Mentor alert APIs return `503 feature_unavailable` until the feature is ready.

Admin access is unchanged. Meeting workflows, meeting logs, and other mentoring operations remain available regardless of risk-insight availability.

## Ownership boundaries

AI Companion keeps its existing provider selection and grounded fallback. The institutional import pipeline, connectors, database models, migrations, seeds, and database permissions are not modified by this feature-availability work.
