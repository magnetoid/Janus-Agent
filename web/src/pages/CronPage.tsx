import {
  type ReactNode,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import {
  CalendarClock,
  CircleAlert,
  Clock,
  Pause,
  Pencil,
  Play,
  Plus,
  Send,
  Trash2,
  UserRound,
  Zap,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectOption } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Spinner } from "@/components/ui/spinner";
import { Textarea } from "@/components/ui/textarea";
import { Toast } from "@/components/ui/toast";
import { DeleteConfirmDialog } from "@/components/DeleteConfirmDialog";
import {
  DEFAULT_SCHEDULE_STATE,
  ScheduleBuilder,
} from "@/components/ScheduleBuilder";
import { api } from "@/lib/api";
import { cronOutcomeLabel, cronOutcomeTone } from "@/lib/cronOutcome";
import type { CronDeliveryTarget, CronJob, ProfileInfo } from "@/lib/api";
import {
  buildScheduleString,
  describeSchedule,
  editableSchedule,
  englishOrdinal,
  type ScheduleBuilderState,
  type ScheduleDescribeStrings,
} from "@/lib/schedule";
import { cn, errorMessage, isoTimeAgo, isoTimeUntil } from "@/lib/utils";
import { useToast } from "@/hooks/use-toast";
import { useConfirmDelete } from "@/hooks/use-confirm-delete";
import { useI18n } from "@/i18n";
import { usePageHeader } from "@/contexts/usePageHeader";
import { PluginSlot } from "@/plugins";

/** How often the open page reloads the list, so relative run times
 * ("Next run in 5m") stay true and runs that happen show up. */
const REFRESH_MS = 30_000;

const LOCAL_ONLY: CronDeliveryTarget[] = [
  { id: "local", name: "Local", home_target_set: true, home_env_var: null },
];

function asText(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function scheduleToEdit(job: CronJob): string {
  return editableSchedule(job.schedule) || asText(job.schedule_display);
}

function truncateText(value: string, maxLength: number): string {
  return value.length > maxLength ? value.slice(0, maxLength) + "…" : value;
}

function getJobPrompt(job: CronJob): string {
  return asText(job.prompt);
}

function getJobName(job: CronJob): string {
  return asText(job.name).trim();
}

/** The job's name, or what it does when it has none. */
function getJobTitle(job: CronJob): string {
  return (
    getJobName(job) || getJobPrompt(job) || asText(job.script) || job.id || "Cron job"
  );
}

function getJobState(job: CronJob): string {
  return asText(job.state) || (job.enabled === false ? "disabled" : "scheduled");
}

function getJobProfile(job: CronJob): string {
  return asText(job.profile) || asText(job.profile_name) || "default";
}

function getJobKey(job: CronJob): string {
  return `${getJobProfile(job)}:${job.id}`;
}

function splitJobKey(key: string): { profile: string; id: string } {
  const idx = key.indexOf(":");
  if (idx === -1) return { profile: "default", id: key };
  return { profile: key.slice(0, idx) || "default", id: key.slice(idx + 1) };
}

function isPausedState(state: string): boolean {
  return state === "paused" || state === "disabled";
}

type StateKey = "paused" | "disabled" | "error" | "completed";

/** A running job carries no badge; only a state that needs a look does. */
const STATE_BADGE: Record<
  StateKey,
  { tone: "warning" | "destructive" | "secondary"; fallback: string }
> = {
  paused: { tone: "warning", fallback: "Paused" },
  disabled: { tone: "secondary", fallback: "Off" },
  error: { tone: "destructive", fallback: "Last run failed" },
  completed: { tone: "secondary", fallback: "Completed" },
};

function isStateKey(state: string): state is StateKey {
  return state in STATE_BADGE;
}

interface JobRowProps {
  job: CronJob;
  title: string;
  scheduleText: string;
  stateBadge: { tone: "warning" | "destructive" | "secondary"; label: string } | null;
  deliverName: string | null;
  profileName: string | null;
  labels: {
    deliverTo: string;
    edit: string;
    last: string;
    next: string;
    pause: string;
    profile: string;
    remove: string;
    resume: string;
    runNow: string;
  };
  onDelete: () => void;
  onEdit: () => void;
  onPauseResume: () => void;
  onTrigger: () => void;
}

function JobRow({
  job,
  title,
  scheduleText,
  stateBadge,
  deliverName,
  profileName,
  labels,
  onDelete,
  onEdit,
  onPauseResume,
  onTrigger,
}: JobRowProps) {
  const state = getJobState(job);
  const paused = isPausedState(state);
  const hasName = Boolean(getJobName(job));
  const promptText = getJobPrompt(job);
  const outcomeLabel = cronOutcomeLabel(job.last_outcome);
  const KindIcon = job.schedule?.kind === "once" ? CalendarClock : Clock;

  const actions = (
    <>
      {/* A finished one-off job has nothing left to pause; it can still
          be run again by hand. */}
      {state !== "completed" && (
        <Button
          ghost
          size="icon"
          title={paused ? labels.resume : labels.pause}
          aria-label={paused ? labels.resume : labels.pause}
          onClick={onPauseResume}
        >
          {paused ? <Play /> : <Pause />}
        </Button>
      )}
      <Button
        ghost
        size="icon"
        title={labels.runNow}
        aria-label={labels.runNow}
        onClick={onTrigger}
      >
        <Zap />
      </Button>
      <Button
        ghost
        size="icon"
        title={labels.edit}
        aria-label={labels.edit}
        onClick={onEdit}
      >
        <Pencil />
      </Button>
      <Button
        ghost
        destructive
        size="icon"
        title={labels.remove}
        aria-label={labels.remove}
        onClick={onDelete}
      >
        <Trash2 />
      </Button>
    </>
  );

  return (
    <li className="group/row flex min-w-0 items-start gap-3 px-3 py-2.5 transition-colors hover:bg-accent/50">
      <KindIcon className="mt-0.5 size-4 shrink-0 text-text-tertiary" aria-hidden />

      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <div className="flex min-w-0 items-center gap-2">
          <span
            className={cn(
              "min-w-0 truncate text-sm",
              hasName ? "font-medium text-foreground" : "italic text-text-secondary",
            )}
            title={title}
          >
            {title}
          </span>
          {stateBadge && (
            <Badge tone={stateBadge.tone} className="shrink-0 text-xs">
              {stateBadge.label}
            </Badge>
          )}
        </div>

        {hasName && promptText && (
          <p className="truncate text-xs text-text-secondary" title={promptText}>
            {promptText}
          </p>
        )}

        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-text-tertiary">
          <span className="font-mono-ui">{scheduleText}</span>
          {outcomeLabel && (
            <Badge tone={cronOutcomeTone(job.last_outcome)} className="shrink-0 text-xs">
              {outcomeLabel}
            </Badge>
          )}
          {job.last_run_at && (
            <span className="shrink-0 tabular-nums">
              {labels.last}{" "}
              <time
                dateTime={job.last_run_at}
                title={new Date(job.last_run_at).toLocaleString()}
              >
                {isoTimeAgo(job.last_run_at)}
              </time>
            </span>
          )}
          {job.next_run_at && !paused && (
            <span className="shrink-0 tabular-nums">
              {labels.next}{" "}
              <time
                dateTime={job.next_run_at}
                title={new Date(job.next_run_at).toLocaleString()}
              >
                {isoTimeUntil(job.next_run_at)}
              </time>
            </span>
          )}
          {deliverName && (
            <span className="inline-flex shrink-0 items-center gap-1">
              <Send className="size-3" aria-label={labels.deliverTo} />
              {deliverName}
            </span>
          )}
          {profileName && (
            <span className="inline-flex shrink-0 items-center gap-1">
              <UserRound className="size-3" aria-label={labels.profile} />
              <span className="font-mono-ui">{profileName}</span>
            </span>
          )}
        </div>

        {job.last_error && (
          <p className="mt-1 flex min-w-0 items-start gap-1.5 text-xs text-destructive">
            <CircleAlert className="mt-px size-3.5 shrink-0" aria-hidden />
            <span className="min-w-0 break-words font-mono-ui">{job.last_error}</span>
          </p>
        )}

        {/* Pulled left so the first icon lines up with the text above. */}
        <div className="-ml-2.5 mt-1 flex items-center gap-0.5 sm:hidden">
          {actions}
        </div>
      </div>

      {/* With a mouse the buttons stay out of the way until the row is
          hovered or focused. Touch screens have no hover, so there they
          are always shown. */}
      <div className="hidden shrink-0 items-center gap-0.5 transition-opacity group-focus-within/row:opacity-100 group-hover/row:opacity-100 sm:flex [@media(hover:hover)]:opacity-0">
        {actions}
      </div>
    </li>
  );
}

function JobListSkeleton() {
  return (
    <div
      className="overflow-hidden rounded-xl border border-border bg-card"
      aria-busy="true"
    >
      {Array.from({ length: 4 }, (_, i) => (
        <div
          key={i}
          className="flex items-start gap-3 border-b border-border px-3 py-3 last:border-b-0"
        >
          <Skeleton className="size-4" />
          <div className="flex flex-1 flex-col gap-2">
            <Skeleton className="h-3.5 w-1/3" />
            <Skeleton className="h-3 w-2/3" />
            <Skeleton className="h-3 w-1/4" />
          </div>
        </div>
      ))}
    </div>
  );
}

export default function CronPage() {
  const [jobs, setJobs] = useState<CronJob[]>([]);
  const [profiles, setProfiles] = useState<ProfileInfo[]>([]);
  const [selectedProfile, setSelectedProfile] = useState("all");
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [deliveryTargets, setDeliveryTargets] =
    useState<CronDeliveryTarget[]>(LOCAL_ONLY);
  const { toast, showToast } = useToast();
  const { t, locale } = useI18n();
  const { setAfterTitle, setEnd } = usePageHeader();

  const text = {
    allProfiles: t.cron.allProfiles ?? "All profiles",
    editJob: t.cron.editJob ?? "Edit job",
    loadFailed: t.cron.loadFailed ?? "Could not load scheduled jobs",
    noJobsHint:
      t.cron.noJobsHint ??
      "A scheduled job runs a prompt on a timetable and can send the result to a chat.",
    profile: t.cron.profile ?? "Profile",
  };

  // English ordinals are a special case ("1st", "2nd", "23rd"); every
  // other locale gets the plain number rather than made-up suffixes.
  const scheduleDescribeStrings: ScheduleDescribeStrings = {
    ...t.cron.scheduleDescribe,
    weekdaysShort: t.cron.scheduleModes.weekdaysShort,
    ordinal: locale === "en" ? englishOrdinal : (n: number) => String(n),
  };

  // New job dialog
  const [createOpen, setCreateOpen] = useState(false);
  // Null until the user picks one: the dialog then follows the list's
  // profile filter, or the default profile when the list shows them all.
  const [createProfileChoice, setCreateProfileChoice] = useState<string | null>(
    null,
  );
  const [name, setName] = useState("");
  const [prompt, setPrompt] = useState("");
  // The whole builder state is kept so switching modes does not erase
  // what was typed; the string sent to the backend is derived on submit.
  const [scheduleState, setScheduleState] = useState<ScheduleBuilderState>(
    DEFAULT_SCHEDULE_STATE,
  );
  const [deliver, setDeliver] = useState("local");
  const [creating, setCreating] = useState(false);

  // Edit job dialog
  const [editJob, setEditJob] = useState<CronJob | null>(null);
  const [editName, setEditName] = useState("");
  const [editPrompt, setEditPrompt] = useState("");
  const [editSchedule, setEditSchedule] = useState("");
  const [editDeliver, setEditDeliver] = useState("local");
  const [saving, setSaving] = useState(false);

  const defaultProfile =
    profiles.find((profile) => profile.is_default)?.name ?? "default";
  const multipleProfiles = profiles.length > 1;
  const createProfile =
    createProfileChoice ??
    (selectedProfile === "all" ? defaultProfile : selectedProfile);

  // Only the newest request may write the list: a slow background
  // refresh must not overwrite the answer for a filter picked after it.
  const latestRequest = useRef(0);

  /** Loads the list. A background refresh that fails keeps the list on
   * screen instead of replacing it with the failure view. */
  const loadJobs = useCallback(
    (options: { background?: boolean } = {}) => {
      const request = ++latestRequest.current;
      api
        .getCronJobs(selectedProfile)
        .then((list) => {
          if (request !== latestRequest.current) return;
          setJobs(list);
          setLoadError(null);
        })
        .catch((e: unknown) => {
          if (request !== latestRequest.current || options.background) return;
          setLoadError(errorMessage(e));
        })
        .finally(() => {
          if (request === latestRequest.current) setLoading(false);
        });
    },
    [selectedProfile],
  );

  useEffect(() => {
    api
      .getProfiles()
      .then((res) => setProfiles(res.profiles))
      .catch(() => setProfiles([]));
  }, []);

  useEffect(() => {
    api
      .getCronDeliveryTargets()
      .then((res) => setDeliveryTargets(res.targets))
      // Local delivery always works, so the dialog stays usable.
      .catch(() => setDeliveryTargets(LOCAL_ONLY));
  }, []);

  useEffect(() => {
    loadJobs();
  }, [loadJobs]);

  // Refresh while the tab is in view, and at once when it comes back.
  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === "visible") loadJobs({ background: true });
    };
    const timer = window.setInterval(refresh, REFRESH_MS);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [loadJobs]);

  useLayoutEffect(() => {
    setEnd(
      <Button size="sm" prefix={<Plus />} onClick={() => setCreateOpen(true)}>
        {t.cron.newJob}
      </Button>,
    );
    return () => {
      setEnd(null);
    };
  }, [setEnd, t.cron.newJob]);

  const closeCreate = () => {
    setCreateOpen(false);
    setCreateProfileChoice(null);
  };

  useLayoutEffect(() => {
    if (loading || loadError) {
      setAfterTitle(null);
      return;
    }
    setAfterTitle(
      <Badge tone="secondary" className="text-xs tabular-nums">
        {jobs.length}
      </Badge>,
    );
    return () => {
      setAfterTitle(null);
    };
  }, [jobs.length, loadError, loading, setAfterTitle]);

  const openEdit = (job: CronJob) => {
    setEditJob(job);
    setEditName(getJobName(job));
    setEditPrompt(getJobPrompt(job));
    setEditSchedule(scheduleToEdit(job));
    setEditDeliver(asText(job.deliver) || "local");
  };

  const targetName = (id: string): string => {
    if (id === "local") return t.cron.delivery.local;
    return deliveryTargets.find((target) => target.id === id)?.name ?? id;
  };

  // A platform that is set up but has no home channel is still offered,
  // with a note, so the user knows what to fix instead of wondering why
  // nothing arrives.
  const deliverLabel = (target: CronDeliveryTarget): string => {
    const base = targetName(target.id);
    if (target.id !== "local" && !target.home_target_set) {
      const hint = t.cron.delivery.needsHomeChannel ?? "set a home channel first";
      return `${base} — ${hint}`;
    }
    return base;
  };

  // The edit dialog always offers the job's current target, even when that
  // platform is no longer set up, so saving does not silently drop it.
  const deliverOptions = (current?: string) => {
    const options = deliveryTargets.map((target) => (
      <SelectOption key={target.id} value={target.id}>
        {deliverLabel(target)}
      </SelectOption>
    ));
    if (current && !deliveryTargets.some((target) => target.id === current)) {
      options.push(
        <SelectOption key={current} value={current}>
          {current}
        </SelectOption>,
      );
    }
    return options;
  };

  const onlyLocalAvailable = deliveryTargets.every(
    (target) => target.id === "local",
  );

  const scheduleString = buildScheduleString(scheduleState);
  const canCreate = Boolean(prompt.trim() && scheduleString) && !creating;
  const canSave = Boolean(editPrompt.trim() && editSchedule.trim()) && !saving;

  const handleCreate = async () => {
    if (!canCreate) return;
    setCreating(true);
    try {
      const created = await api.createCronJob(
        {
          prompt: prompt.trim(),
          schedule: scheduleString,
          name: name.trim() || undefined,
          deliver,
        },
        createProfile,
      );
      showToast(
        `${t.common.create}: "${truncateText(getJobTitle(created), 30)}"`,
        "success",
      );
      setName("");
      setPrompt("");
      setScheduleState(DEFAULT_SCHEDULE_STATE);
      setDeliver("local");
      closeCreate();
      // Show the new job even when the list is filtered to another profile.
      if (selectedProfile !== "all" && selectedProfile !== createProfile) {
        setSelectedProfile(createProfile);
      } else {
        loadJobs();
      }
    } catch (e) {
      showToast(`${t.config.failedToSave}: ${errorMessage(e)}`, "error");
    } finally {
      setCreating(false);
    }
  };

  const handleSave = async () => {
    if (!editJob || !canSave) return;
    setSaving(true);
    try {
      await api.updateCronJob(
        editJob.id,
        {
          prompt: editPrompt.trim(),
          // Sent only when changed: saving a schedule counts its next run
          // from now, and refuses a one-off time that has passed.
          ...(editSchedule.trim() !== scheduleToEdit(editJob) && {
            schedule: editSchedule.trim(),
          }),
          name: editName.trim(),
          deliver: editDeliver,
        },
        getJobProfile(editJob),
      );
      showToast(
        `${t.common.save}: "${truncateText(editName.trim() || editPrompt.trim(), 30)}"`,
        "success",
      );
      setEditJob(null);
      loadJobs();
    } catch (e) {
      showToast(`${t.config.failedToSave}: ${errorMessage(e)}`, "error");
    } finally {
      setSaving(false);
    }
  };

  const handlePauseResume = async (job: CronJob) => {
    const resume = isPausedState(getJobState(job));
    const profile = getJobProfile(job);
    try {
      if (resume) await api.resumeCronJob(job.id, profile);
      else await api.pauseCronJob(job.id, profile);
      showToast(
        `${resume ? t.cron.resume : t.cron.pause}: "${truncateText(getJobTitle(job), 30)}"`,
        "success",
      );
      loadJobs();
    } catch (e) {
      showToast(`${t.status.error}: ${errorMessage(e)}`, "error");
    }
  };

  const handleTrigger = async (job: CronJob) => {
    try {
      await api.triggerCronJob(job.id, getJobProfile(job));
      showToast(
        `${t.cron.triggerNow}: "${truncateText(getJobTitle(job), 30)}"`,
        "success",
      );
      loadJobs();
    } catch (e) {
      showToast(`${t.status.error}: ${errorMessage(e)}`, "error");
    }
  };

  const jobDelete = useConfirmDelete({
    onDelete: useCallback(
      async (key: string) => {
        const { profile, id } = splitJobKey(key);
        const job = jobs.find((j) => getJobKey(j) === key);
        try {
          await api.deleteCronJob(id, profile);
          showToast(
            `${t.common.delete}: "${job ? truncateText(getJobTitle(job), 30) : id}"`,
            "success",
          );
          loadJobs();
        } catch (e) {
          showToast(`${t.status.error}: ${errorMessage(e)}`, "error");
          throw e;
        }
      },
      [jobs, loadJobs, showToast, t.common.delete, t.status.error],
    ),
  });

  const pendingJob = jobDelete.pendingId
    ? jobs.find((j) => getJobKey(j) === jobDelete.pendingId)
    : null;

  const stateBadgeFor = (job: CronJob) => {
    const state = getJobState(job);
    if (state === "scheduled") return null;
    if (!isStateKey(state)) return { tone: "secondary" as const, label: state };
    return {
      tone: STATE_BADGE[state].tone,
      label: t.cron.stateLabels?.[state] ?? STATE_BADGE[state].fallback,
    };
  };

  const rowLabels = {
    deliverTo: t.cron.deliverTo,
    edit: text.editJob,
    last: t.cron.last,
    next: t.cron.next,
    pause: t.cron.pause,
    profile: text.profile,
    remove: t.common.delete,
    resume: t.cron.resume,
    runNow: t.cron.triggerNow,
  };

  let body: ReactNode;
  if (loading) {
    body = <JobListSkeleton />;
  } else if (loadError) {
    body = (
      <EmptyState
        icon={CircleAlert}
        title={text.loadFailed}
        description={loadError}
        action={
          <Button
            outlined
            size="sm"
            onClick={() => {
              setLoading(true);
              loadJobs();
            }}
          >
            {t.common.retry}
          </Button>
        }
      />
    );
  } else if (jobs.length === 0) {
    body = (
      <EmptyState
        icon={Clock}
        title={t.cron.noJobs}
        description={text.noJobsHint}
        action={
          <Button
            outlined
            size="sm"
            prefix={<Plus />}
            onClick={() => setCreateOpen(true)}
          >
            {t.cron.newJob}
          </Button>
        }
      />
    );
  } else {
    body = (
      <ul
        aria-label={t.cron.scheduledJobs}
        className="min-w-0 divide-y divide-border overflow-hidden rounded-xl border border-border bg-card"
      >
        {jobs.map((job) => {
          const key = getJobKey(job);
          const deliverId = asText(job.deliver);
          return (
            <JobRow
              key={key}
              job={job}
              title={getJobTitle(job)}
              scheduleText={describeSchedule(
                job.schedule,
                asText(job.schedule_display) || asText(job.schedule?.display),
                scheduleDescribeStrings,
              )}
              stateBadge={stateBadgeFor(job)}
              deliverName={
                deliverId && deliverId !== "local" ? targetName(deliverId) : null
              }
              profileName={
                selectedProfile === "all" && multipleProfiles
                  ? getJobProfile(job)
                  : null
              }
              labels={rowLabels}
              onDelete={() => jobDelete.requestDelete(key)}
              onEdit={() => openEdit(job)}
              onPauseResume={() => void handlePauseResume(job)}
              onTrigger={() => void handleTrigger(job)}
            />
          );
        })}
      </ul>
    );
  }

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PluginSlot name="cron:top" />
      <Toast toast={toast} />

      <DeleteConfirmDialog
        open={jobDelete.isOpen}
        onCancel={jobDelete.cancel}
        onConfirm={jobDelete.confirm}
        title={t.cron.confirmDeleteTitle}
        description={
          pendingJob
            ? `"${truncateText(getJobTitle(pendingJob), 40)}" — ${t.cron.confirmDeleteMessage}`
            : t.cron.confirmDeleteMessage
        }
        loading={jobDelete.isDeleting}
      />

      <Dialog
        open={createOpen}
        onOpenChange={(open) => {
          if (creating) return;
          if (open) setCreateOpen(true);
          else closeCreate();
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t.cron.newJob}</DialogTitle>
          </DialogHeader>

          <div className="mt-4 grid gap-4">
            {multipleProfiles && (
              <div className="grid gap-1.5">
                <Label htmlFor="cron-profile">{text.profile}</Label>
                <Select
                  id="cron-profile"
                  value={createProfile}
                  onValueChange={setCreateProfileChoice}
                >
                  {profiles.map((profile) => (
                    <SelectOption key={profile.name} value={profile.name}>
                      {profile.name}
                    </SelectOption>
                  ))}
                </Select>
              </div>
            )}

            <div className="grid gap-1.5">
              <Label htmlFor="cron-name">{t.cron.nameOptional}</Label>
              <Input
                id="cron-name"
                placeholder={t.cron.namePlaceholder}
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </div>

            <div className="grid gap-1.5">
              <Label htmlFor="cron-prompt">{t.cron.prompt}</Label>
              <Textarea
                id="cron-prompt"
                className="min-h-24"
                placeholder={t.cron.promptPlaceholder}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
              />
            </div>

            <ScheduleBuilder value={scheduleState} onChange={setScheduleState} />

            <div className="grid gap-1.5">
              <Label htmlFor="cron-deliver">{t.cron.deliverTo}</Label>
              <Select id="cron-deliver" value={deliver} onValueChange={setDeliver}>
                {deliverOptions()}
              </Select>
              {onlyLocalAvailable && (
                <p className="text-xs text-text-tertiary">
                  {t.cron.delivery.noneConfigured ??
                    "No messaging platforms configured. Set one up under Channels to deliver reports."}
                </p>
              )}
            </div>
          </div>

          <DialogFooter>
            <Button outlined onClick={closeCreate} disabled={creating}>
              {t.common.cancel}
            </Button>
            <Button
              onClick={() => void handleCreate()}
              disabled={!canCreate}
              prefix={creating ? <Spinner /> : undefined}
            >
              {creating ? t.common.creating : t.common.create}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={editJob !== null}
        onOpenChange={(open) => {
          if (!open && !saving) setEditJob(null);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{text.editJob}</DialogTitle>
          </DialogHeader>

          <div className="mt-4 grid gap-4">
            <div className="grid gap-1.5">
              <Label htmlFor="edit-cron-name">{t.cron.nameOptional}</Label>
              <Input
                id="edit-cron-name"
                placeholder={t.cron.namePlaceholder}
                value={editName}
                onChange={(e) => setEditName(e.target.value)}
              />
            </div>

            <div className="grid gap-1.5">
              <Label htmlFor="edit-cron-prompt">{t.cron.prompt}</Label>
              <Textarea
                id="edit-cron-prompt"
                className="min-h-24"
                placeholder={t.cron.promptPlaceholder}
                value={editPrompt}
                onChange={(e) => setEditPrompt(e.target.value)}
              />
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div className="grid gap-1.5">
                <Label htmlFor="edit-cron-schedule">{t.cron.schedule}</Label>
                <Input
                  id="edit-cron-schedule"
                  className="font-mono-ui"
                  placeholder={t.cron.schedulePlaceholder}
                  value={editSchedule}
                  onChange={(e) => setEditSchedule(e.target.value)}
                />
              </div>

              <div className="grid gap-1.5">
                <Label htmlFor="edit-cron-deliver">{t.cron.deliverTo}</Label>
                <Select
                  id="edit-cron-deliver"
                  value={editDeliver}
                  onValueChange={setEditDeliver}
                >
                  {deliverOptions(editDeliver)}
                </Select>
              </div>
            </div>
          </div>

          <DialogFooter>
            <Button outlined onClick={() => setEditJob(null)} disabled={saving}>
              {t.common.cancel}
            </Button>
            <Button
              onClick={() => void handleSave()}
              disabled={!canSave}
              prefix={saving ? <Spinner /> : undefined}
            >
              {saving ? t.common.saving : t.common.save}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {multipleProfiles && (
        <div className="w-48">
          <Label htmlFor="cron-profile-filter" className="sr-only">
            {text.profile}
          </Label>
          <Select
            id="cron-profile-filter"
            value={selectedProfile}
            onValueChange={setSelectedProfile}
          >
            <SelectOption value="all">{text.allProfiles}</SelectOption>
            {profiles.map((profile) => (
              <SelectOption key={profile.name} value={profile.name}>
                {profile.name}
              </SelectOption>
            ))}
          </Select>
        </div>
      )}

      {body}

      <PluginSlot name="cron:bottom" />
    </div>
  );
}
