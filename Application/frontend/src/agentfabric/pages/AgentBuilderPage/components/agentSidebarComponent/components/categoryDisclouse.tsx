import { memo, useCallback } from "react";
import { ForwardedIconComponent } from "@/components/common/genericIconComponent";
import {
  Disclosure,
  DisclosureContent,
  DisclosureTrigger,
} from "@/components/ui/disclosure";
import { SidebarMenuButton, SidebarMenuItem } from "@/components/ui/sidebar";
import type { APIClassType } from "@/types/api";
import { getCategoryAccentColor } from "../helpers/get-category-accent-color";
import SidebarItemsList from "./sidebarItemsList";
import { useTranslation } from 'react-i18next';

export const CategoryDisclosure = memo(function CategoryDisclosure({
  item,
  rowIndex = 0,
  openCategories,
  setOpenCategories,
  dataFilter,
  nodeColors,
  onDragStart,
  sensitiveSort,
  readOnly = false,
}: {
  item: any;
  /** Position in the rendered list, for the alternating surface. */
  rowIndex?: number;
  openCategories: string[];
  setOpenCategories;
  dataFilter: any;
  nodeColors: any;
  onDragStart: (
    event: React.DragEvent<any>,
    data: { type: string; node?: APIClassType },
  ) => void;
  sensitiveSort: (a: any, b: any) => number;
  readOnly?: boolean;
}) {
  const handleKeyDownInput = useCallback(
    (e: React.KeyboardEvent<HTMLDivElement>) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        setOpenCategories((prev) =>
          prev.includes(item.name)
            ? prev.filter((cat) => cat !== item.name)
            : [...prev, item.name],
        );
      }
    },
    [item.name, setOpenCategories],
  );

  const { t } = useTranslation();
  const isOpen = openCategories.includes(item.name);
  const itemCount = Object.keys(dataFilter[item.name] ?? {}).length;
  const accentColor = getCategoryAccentColor(item.name, nodeColors);
  const handleOpenChange = useCallback(
    (isOpen: boolean) => {
      setOpenCategories((prev) =>
        isOpen ? [...prev, item.name] : prev.filter((cat) => cat !== item.name),
      );
    },
    [item.name, setOpenCategories],
  );
  return (
    <Disclosure open={isOpen} onOpenChange={handleOpenChange}>
      <SidebarMenuItem>
        <DisclosureTrigger className="group/collapsible">
          <SidebarMenuButton asChild>
            <div
              data-testid={`disclosure-${item.display_name.toLocaleLowerCase()}`}
              role="button"
              tabIndex={0}
              onKeyDown={handleKeyDownInput}
              /* A BAR, not a text row. The 2px left border is gone: a hairline
                 on the edge of a transparent row reads as a tick in the margin,
                 and once every row is a surface of its own there is nothing for
                 it to divide. The accent arrives as the icon chip instead --
                 the same signal at a size you can actually see.

                 Banding is `rowIndex % 2` over `bg-card` / `bg-muted/60` rather
                 than two literal colours, so it follows the theme into dark
                 mode instead of painting white-on-dark. */
              className={`user-select-none relative mb-1 flex cursor-pointer items-center gap-2.5 rounded-xl px-2.5 py-2 ring-1 ring-inset transition-all duration-200 ${
                rowIndex % 2 === 0
                  ? "bg-card ring-border/60"
                  : "bg-muted/60 ring-border/40"
              } hover:-translate-y-px hover:ring-border`}
              style={{
                /* THE GLOW, as a shadow rather than a filter: a `drop-shadow`
                   on a rounded element haloes its corners. Tinted with the
                   row's own accent so thirteen rows do not glow identically,
                   and kept low so the list still reads as a list. */
                boxShadow: `0 1px 2px rgb(16 18 22 / 0.04), 0 6px 16px -10px ${accentColor}66`,
              }}
              onMouseEnter={(e) => {
                e.currentTarget.style.boxShadow = `0 1px 3px rgb(16 18 22 / 0.06), 0 10px 24px -10px ${accentColor}99`;
              }}
              onMouseLeave={(e) => {
                e.currentTarget.style.boxShadow = `0 1px 2px rgb(16 18 22 / 0.04), 0 6px 16px -10px ${accentColor}66`;
              }}
            >
              {/* The icon in a tinted chip of its own. On a striped list a bare
                  glyph in accent colour sinks into whichever band is behind it;
                  a chip gives it a constant ground. */}
              <span
                data-slot="icon"
                className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg"
                style={{ backgroundColor: `${accentColor}1F`, color: accentColor }}
              >
                <ForwardedIconComponent
                  name={item.icon}
                  className="h-[15px] w-[15px]"
                />
              </span>
              {/* The LABEL is foreground, not accent. Thirteen rows of coloured
                  text is thirteen things shouting; colour belongs to the chip
                  and the count, the name belongs to the reader. */}
              <span
                data-slot="label"
                className="flex-1 truncate text-[13px] font-semibold text-foreground"
              >
                {t(item.display_name)}
              </span>
              <span
                data-slot="count"
                className="rounded-md px-1.5 py-0.5 text-[11px] font-bold tabular-nums"
                style={{ backgroundColor: `${accentColor}1F`, color: accentColor }}
              >
                {itemCount}
              </span>
              <ForwardedIconComponent
                name="ChevronRight"
                className="h-4 w-4 text-muted-foreground transition-all group-aria-expanded/collapsible:rotate-90"
              />
            </div>
          </SidebarMenuButton>
        </DisclosureTrigger>
        <DisclosureContent>
          <SidebarItemsList
            item={item}
            dataFilter={dataFilter}
            nodeColors={nodeColors}
            onDragStart={onDragStart}
            sensitiveSort={sensitiveSort}
            readOnly={readOnly}
          />
        </DisclosureContent>
      </SidebarMenuItem>
    </Disclosure>
  );
});

CategoryDisclosure.displayName = "CategoryDisclosure";
