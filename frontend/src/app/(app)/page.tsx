import type { Metadata } from "next";
import { ChatWorkspace } from "@/components/ChatWorkspace";

export const metadata: Metadata = { title: "Ask Jarvis" };

export default function AskPage() {
  return <ChatWorkspace />;
}
