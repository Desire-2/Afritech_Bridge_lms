import InstructorLayoutClient from "./InstructorLayoutClient";

export const dynamic = "force-dynamic";

export default function InstructorLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return <InstructorLayoutClient>{children}</InstructorLayoutClient>;
}
