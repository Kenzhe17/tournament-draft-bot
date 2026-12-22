import { toast } from "sonner";

export async function copyText(text: string, success: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    toast.success(success);
    return true;
  } catch {
    toast.error("Не удалось скопировать. Разрешите доступ к буферу обмена.");
    return false;
  }
}
