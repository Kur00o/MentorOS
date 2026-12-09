import type { ReactNode } from "react";
import { ArrowLeft, Clock3, RefreshCw } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { useFeatureAvailability } from "@/lib/queries";
import { Button, Skeleton } from "@/ui/core";

export function ComingSoon({ title, description }: { title: string; description?: string }) {
  const navigate = useNavigate();
  return (
    <section className="mx-auto flex min-h-[58vh] max-w-2xl flex-col items-center justify-center px-5 text-center">
      <div className="grid h-14 w-14 place-items-center rounded-2xl bg-pen-wash text-pen-deep"><Clock3 size={25} /></div>
      <div className="readout mt-6">FEATURE NOT CONNECTED</div>
      <h1 className="mt-2 font-display text-4xl tracking-[-0.04em]">{title} is coming soon.</h1>
      <p className="mt-3 max-w-lg text-sm leading-6 text-graphite">{description || "This feature will become available automatically once the institution completes the required integration."}</p>
      <div className="mt-7 flex flex-wrap justify-center gap-2">
        <Button variant="ink" icon={<ArrowLeft size={15} />} onClick={() => navigate(-1)}>Go back</Button>
      </div>
    </section>
  );
}

export function FeatureGate({ feature, children }: { feature: string; children: ReactNode }) {
  const availability = useFeatureAvailability();
  if (availability.isLoading) return <div className="space-y-4"><Skeleton className="h-12 w-64" /><Skeleton className="h-64 w-full" /></div>;
  if (availability.isError) {
    return (
      <section className="mx-auto flex min-h-[50vh] max-w-xl flex-col items-center justify-center text-center">
        <div className="readout">FEATURE STATUS UNAVAILABLE</div>
        <h1 className="mt-2 font-display text-3xl">We couldn't verify this feature.</h1>
        <p className="mt-2 text-sm text-graphite">Try again before using this area. We won't assume an integration is ready when its status cannot be checked.</p>
        <Button className="mt-5" variant="outline" icon={<RefreshCw size={14} />} onClick={() => availability.refetch()}>Retry</Button>
      </section>
    );
  }
  const state = availability.data?.features?.[feature];
  if (!state || state.status !== "configured") return <ComingSoon title={state?.label ?? "This feature"} description={state?.message} />;
  return <>{children}</>;
}

export function FeatureNotice({
  feature,
  title,
  description,
  force = false,
}: {
  feature: string;
  title?: string;
  description?: string;
  force?: boolean;
}) {
  const availability = useFeatureAvailability();
  if (availability.isLoading) return <Skeleton className="h-28 w-full" />;
  if (availability.isError) return <p className="rounded-lg bg-paper-deep/60 p-4 text-sm text-graphite">Feature availability could not be verified. Retry the page to check again.</p>;
  const state = availability.data?.features?.[feature];
  if (state?.status === "configured" && !force) return null;
  return (
    <div className="flex items-start gap-3 rounded-lg bg-paper-deep/60 p-4 hairline">
      <span className="grid h-9 w-9 shrink-0 place-items-center rounded-md bg-pen-wash text-pen-deep"><Clock3 size={17} /></span>
      <div><div className="text-sm font-semibold">{title || state?.label || "Feature"} · Coming soon</div><p className="mt-1 text-xs leading-5 text-graphite">{description || state?.message || "This feature will become available when the required institutional integrations are configured."}</p></div>
    </div>
  );
}

export function FeatureContent({
  feature,
  children,
  ready = true,
  unavailableDescription,
}: {
  feature: string;
  children: ReactNode;
  ready?: boolean;
  unavailableDescription?: string;
}) {
  const availability = useFeatureAvailability();
  if (availability.isLoading) return <Skeleton className="h-40 w-full" />;
  if (availability.isError) return <FeatureNotice feature={feature} />;
  const state = availability.data?.features?.[feature];
  if (!state || state.status !== "configured") return <FeatureNotice feature={feature} />;
  if (!ready) {
    return (
      <FeatureNotice
        feature={feature}
        title={state.label}
        description={unavailableDescription || "Your individual record is still missing one or more required data pillars. This section will appear when your data is complete."}
        force
      />
    );
  }
  return <>{children}</>;
}
