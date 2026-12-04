import PwcLogo from "@/assets/pwc-logo.svg?react";

export default function LogoIcon() {
  return (
    <div className="relative flex h-8 w-8 items-center justify-center rounded-md bg-muted">
      <div className="flex h-8 w-8 items-center justify-center">
        <PwcLogo
          title="PwC Logo"
          className="absolute h-[18px] w-[18px]"
        />
      </div>
    </div>
  );
}
