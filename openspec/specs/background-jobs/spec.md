# background-jobs Specification

## Purpose

Runs work in the background that must outlive a single request and a single run of the app: one-off and recurring jobs that are stored, retried, resumed and observable.

## Requirements

### Requirement: Jobs are stored and survive restarts
The system SHALL store every job in the app database. Pending and interrupted jobs MUST continue after the app restarts. A job that was running when the app stopped MUST run again, so job work is written to be safe to repeat.

#### Scenario: Pending job after restart
- **WHEN** the app restarts with a job still pending
- **THEN** the job runs at its due time

#### Scenario: Interrupted job
- **WHEN** the app stops while a job is running
- **THEN** after the next start the job runs again from the beginning
- **AND** the interruption does not count as a failed attempt

#### Scenario: Upgrade from an earlier version
- **WHEN** the app starts on data from the previous schema generation
- **THEN** its existing data is kept and the job store is added

### Requirement: One-off and recurring jobs
The system SHALL run a one-off job now or at a given time, and a recurring job every N minutes or at a time of day. After time away, a recurring job MUST run once, not once per missed slot.

#### Scenario: Run at a time
- **WHEN** a job is scheduled for a future time
- **THEN** it does not run before that time and runs after it

#### Scenario: Every N minutes
- **WHEN** a recurring job is set to every 30 minutes
- **THEN** a run is created 30 minutes after the previous one was due

#### Scenario: Time of day
- **WHEN** a recurring job is set to 09:00
- **THEN** it runs once a day at 09:00 local time

#### Scenario: App was closed for days
- **WHEN** the app starts after missing several slots of a recurring job
- **THEN** the job runs once and the next run follows the normal rhythm

### Requirement: Failed jobs are retried with backoff
The system SHALL retry a failed job after a delay that grows exponentially, up to a maximum number of attempts set per job kind, then mark it failed. A failure that cannot succeed, such as rejected credentials, MUST stop retrying at once and mark the job failed.

#### Scenario: Temporary failure
- **WHEN** a job fails because a service is unreachable
- **THEN** it is tried again after a longer delay each time, up to its limit

#### Scenario: Attempts exhausted
- **WHEN** a job fails on its last allowed attempt
- **THEN** its status is failed and it is not run again

#### Scenario: Rejected credentials
- **WHEN** a job fails because a vendor rejected the credentials
- **THEN** it is marked failed without further attempts

### Requirement: Jobs can be cancelled
The system SHALL cancel a pending job so it never runs, and ask a running job to stop. A running job that stops is marked cancelled.

#### Scenario: Cancel pending
- **WHEN** a pending job is cancelled
- **THEN** its status is cancelled and it does not run

#### Scenario: Cancel running
- **WHEN** a running job is cancelled
- **THEN** it is asked to stop
- **AND** once it stops its status is cancelled

#### Scenario: Cancel a finished job
- **WHEN** a job that has already finished is cancelled
- **THEN** the request is refused and the status is unchanged

### Requirement: Concurrency is limited per kind
The system SHALL run no more jobs of one kind at once than that kind allows. Further due jobs of the kind MUST wait, in due-time order.

#### Scenario: Limit reached
- **WHEN** more jobs of a kind are due than its limit
- **THEN** only the allowed number run and the rest stay pending until one finishes

### Requirement: Jobs do not run while data is deleted or restored
The system MUST NOT run jobs while all data is being deleted or a backup is being restored. Running jobs are asked to stop first, and the data operation is refused with a clear message if one does not stop in time.

#### Scenario: Delete all while a job runs
- **WHEN** the user deletes all data while a job is running
- **THEN** the job is asked to stop and the deletion proceeds once it has

#### Scenario: Job will not stop
- **WHEN** a running job does not stop within the time allowed
- **THEN** the deletion or restore is refused and tells the user to try again
- **AND** no data has been changed

#### Scenario: After the operation
- **WHEN** a restore has finished
- **THEN** jobs run again, using the restored data

### Requirement: Job status is readable
The system SHALL expose each job's kind, status (pending, running, succeeded, failed, cancelled), attempt count, times and last error through the API. The error MUST be a message that is safe to show: it holds no secrets, file paths or transcript text.

#### Scenario: Failed job
- **WHEN** a job failed
- **THEN** its status, attempts and a safe error message can be read

#### Scenario: Unexpected error
- **WHEN** a job fails with an error the system does not recognise
- **THEN** the stored message is generic and the details appear only in the debug log

#### Scenario: Unknown job
- **WHEN** a job id does not exist
- **THEN** the API reports that it was not found

### Requirement: New job kinds only add their work
The system SHALL let a new kind of job be added by implementing its work and declaring its settings (attempt limit, backoff, concurrency, timeout). Scheduling, retries, status, events and logging MUST be provided for every kind.

#### Scenario: A new kind
- **WHEN** a kind is registered
- **THEN** it can be scheduled, retried, cancelled and read through the same API as every other kind

#### Scenario: Kind removed by a newer version
- **WHEN** a stored job names a kind this version does not have
- **THEN** it is marked failed with a plain message and does not block other jobs

### Requirement: Jobs stay off the request path
The system SHALL run jobs outside the threads that answer API requests, so a slow or failing job does not delay the app's API.

#### Scenario: Slow job
- **WHEN** a job is running for a long time
- **THEN** API requests are still answered promptly
