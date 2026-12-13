import { Alert, Button, PageHeader } from "../ui";

export function LibraryUnavailable({
  title = "My Library is not available",
  message,
  onRetry,
}: {
  title?: string;
  message: string;
  onRetry?: () => void;
}) {
  return (
    <section className="space-y-4">
      <PageHeader title={title} description="Private library access is turned off on this server." />
      <Alert tone="warn">
        <span>{message}</span>
      </Alert>
      {onRetry && (
        <Button variant="outline" onClick={onRetry}>
          Try again
        </Button>
      )}
    </section>
  );
}
