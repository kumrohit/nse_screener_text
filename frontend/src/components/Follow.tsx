import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { fetchFollowed, followScreen, unfollowScreen, type Spec } from "../api/client";
import { Button } from "./ui";

/** Follow / unfollow a screen: it then shows on Today, feeds the top-5
 * shortlist, and the Telegram bot alerts on it and tracks it weekly. */
export function FollowButton({ name, spec, hash, disabled }: { name: string; spec: Spec; hash: string | null; disabled?: boolean }) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["followed"], queryFn: fetchFollowed });
  const on = !!hash && (list.data ?? []).some((f) => f.spec_hash === hash);
  const m = useMutation({
    mutationFn: () => (on ? unfollowScreen(hash!) : followScreen(name, spec)),
    onSuccess: (rows) => {
      qc.setQueryData(["followed"], rows);
      void qc.invalidateQueries({ queryKey: ["picks"] });
    },
  });
  return (
    <Button onClick={() => m.mutate()} disabled={disabled || !hash || m.isPending || list.isLoading}
      title={on ? "Stop following: it leaves Today, the shortlist and the bot's alerts"
        : "Show it on Today, use it for the top-5 shortlist, and get the bot's alerts and weekly tracking for it"}>
      {on ? "★ Following" : "☆ Follow"}
    </Button>
  );
}
