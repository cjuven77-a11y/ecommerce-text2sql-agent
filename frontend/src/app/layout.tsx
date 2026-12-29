import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "企业电商数据分析助手 - 智能 SQL 查询助手",
  description: "通过自然语言对话，智能生成 SQL 查询，分析企业电商数据",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="zh-CN" className="h-full antialiased dark">
      <body className="h-full bg-background text-foreground">{children}</body>
    </html>
  );
}
