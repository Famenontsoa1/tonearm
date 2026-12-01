import type { JobState } from "../types";
import { Icon } from "./Icon";
import { Meter } from "./Meter";

/** The bottom bar. GUESS: shows the last job until the server's event stream exists. */
export function JobBar({ job }: { job: JobState | null }) {
  return (
    <footer className="jobbar" aria-label="Jobs">
      <div className="job-who">
        <div className="job-icon">{job ? <Icon name="check" size={22} /> : null}</div>
        <div className="ellipsis">
          <div className={`job-title ellipsis${job ? "" : " idle"}`}>{job?.title ?? "Nothing running"}</div>
          <div className="job-detail ellipsis">{job?.detail ?? "Jobs you start show up here"}</div>
        </div>
      </div>
      <div>
        <Meter progress={job ? job.progress : 0} />
        <div className="job-summary ellipsis">{job?.summary ?? " "}</div>
      </div>
      <div className="job-end">
        <button className="icon-btn" aria-label="Show the job log" title="Job log"><Icon name="list" /></button>
      </div>
    </footer>
  );
}
