import {
  ArrowLeft,
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  CircleHelp,
  Info,
  Lightbulb,
  Sparkles,
  X,
} from "lucide-react";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { clsx, type ClassValue } from "clsx";
import type {
  GuideAPI,
  GuideConfig,
  GuideState,
  PopoverConfig,
  StepAnimationDirection,
  StepConfigurationType,
  StepInterface,
  TourInterface,
} from "./types";

function cn(...inputs: ClassValue[]) {
  return clsx(inputs);
}

function resolveBannerJustifyContent(
  contentJustify?: string,
): React.CSSProperties["justifyContent"] {
  switch (contentJustify) {
    case "left":
      return "flex-start";
    case "right":
      return "flex-end";
    case "justify-around":
      return "space-around";
    case "justify-evenly":
      return "space-evenly";
    case "justify-between":
    default:
      return "space-between";
  }
}

const ICONS = {
  ArrowRight: <ArrowRight className="size-4" />,
  ChevronRight: <ChevronRight className="size-4" />,
  ArrowLeft: <ArrowLeft className="size-4" />,
  ChevronLeft: <ChevronLeft className="size-4" />,
  info: (
    <svg
      className="h-[12px] w-[12px]"
      stroke="currentColor"
      fill="currentColor"
      strokeWidth="0"
      viewBox="0 0 16 16"
      height="200px"
      width="200px"
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d="m9.708 6.075-3.024.379-.108.502.595.108c.387.093.464.232.38.619l-.975 4.577c-.255 1.183.14 1.74 1.067 1.74.72 0 1.554-.332 1.933-.789l.116-.549c-.263.232-.65.325-.905.325-.363 0-.494-.255-.402-.704zm.091-2.755a1.32 1.32 0 1 1-2.64 0 1.32 1.32 0 0 1 2.64 0"></path>
    </svg>
  ),
  sparkles: <Sparkles className="h-[12px] w-[12px]" />,
  lightbulb: <Lightbulb className="h-[12px] w-[12px]" />,
  question: <CircleHelp className="h-[12px] w-[12px]" />,
};

// Beacon Component
interface BeaconProps {
  elementRect: DOMRect | null;
  show: boolean;
  type?: "badge" | "hotspot" | "label";
  position?:
    | "left"
    | "right"
    | "top"
    | "bottom"
    | "center"
    | "top-left"
    | "top-right"
    | "bottom-left"
    | "bottom-right"
    | "center-left"
    | "center-right"
    | "center-top"
    | "center-bottom";
  icon?: string;
  label?: string;
  hotspotInset?: number;
  badgeInset?: number;
  labelInset?: number;
  onClick?: () => void;
  onMouseEnter?: () => void;
  onMouseLeave?: () => void;
  className?: string;
  defaultStyles?: React.CSSProperties;
}

function Beacon({
  elementRect,
  show,
  type = "hotspot",
  position = "right",
  icon = "info",
  label,
  hotspotInset = 8,
  badgeInset = 8,
  labelInset = 8,
  onClick,
  onMouseEnter,
  onMouseLeave,
  defaultStyles,
  className = "",
}: BeaconProps) {
  if (!show || !elementRect) return null;

  const getInsetForType = (): number => {
    switch (type) {
      case "hotspot":
        return hotspotInset;
      case "badge":
        return badgeInset;
      case "label":
        return labelInset;
      default:
        return 8;
    }
  };

  const getPositionStyles = (): React.CSSProperties => {
    const inset = getInsetForType();
    const baseStyle: React.CSSProperties = {
      ...defaultStyles,
      position: "fixed",
      zIndex: 10000,
      transform: "translate(-50%, -50%)",
    };

    switch (position) {
      case "top":
        return {
          ...baseStyle,
          top: elementRect.top + inset,
          left: elementRect.left + elementRect.width / 2,
        };
      case "bottom":
        return {
          ...baseStyle,
          top: elementRect.bottom - inset,
          left: elementRect.left + elementRect.width / 2,
        };
      case "left":
        return {
          ...baseStyle,
          top: elementRect.top + elementRect.height / 2,
          left: elementRect.left + inset,
        };
      case "right":
        return {
          ...baseStyle,
          top: elementRect.top + elementRect.height / 2,
          left: elementRect.right - inset,
        };
      case "center":
        return {
          ...baseStyle,
          top: elementRect.top + elementRect.height / 2,
          left: elementRect.left + elementRect.width / 2,
        };
      case "top-left":
        return { ...baseStyle, top: elementRect.top + inset, left: elementRect.left + inset };
      case "top-right":
        return { ...baseStyle, top: elementRect.top + inset, left: elementRect.right - inset };
      case "bottom-left":
        return {
          ...baseStyle,
          top: elementRect.bottom - inset,
          left: elementRect.left + inset,
        };
      case "bottom-right":
        return {
          ...baseStyle,
          top: elementRect.bottom - inset,
          left: elementRect.right - inset,
        };
      case "center-left":
        return {
          ...baseStyle,
          top: elementRect.top + elementRect.height / 2,
          left: elementRect.left + inset,
        };
      case "center-right":
        return {
          ...baseStyle,
          top: elementRect.top + elementRect.height / 2,
          transform: "translate(0, -50%)",
          left: elementRect.right - inset,
        };
      case "center-top":
        return {
          ...baseStyle,
          top: elementRect.top + inset,
          left: elementRect.left + elementRect.width / 2,
        };
      case "center-bottom":
        return {
          ...baseStyle,
          top: elementRect.bottom - inset,
          left: elementRect.left + elementRect.width / 2,
        };
      default:
        return { ...baseStyle, top: elementRect.top + inset, left: elementRect.right - inset };
    }
  };

  const getBeaconContent = () => {
    switch (type) {
      case "badge":
        return (
          <div className="guide-beacon-badge flex h-[22px] w-[22px] items-center justify-center rounded-[var(--badge-radius)] bg-[var(--badge-bg)] text-[var(--badge-text)] shadow-lg">
            {ICONS[icon as keyof typeof ICONS] || <Info className="h-[14px] w-[14px]" />}
          </div>
        );
      case "hotspot":
        return (
          <div className="guide-beacon-hotspot relative">
            <div className="animate-beaconPing absolute inset-0 animate-ping rounded-full bg-[var(--beacon-bg)] opacity-75" />
            <div className="relative h-[12px] w-[12px] rounded-full bg-[var(--beacon-bg)] p-1" />
          </div>
        );
      case "label":
        return (
          <div className="guide-beacon-label rounded-[var(--badge-radius)] bg-[var(--badge-bg)] p-[0_5px] text-xs text-[var(--badge-text)] shadow-lg">
            {label || "New"}
          </div>
        );
      default:
        return null;
    }
  };

  return (
    <div
      className={cn("guide-beacon", className)}
      style={getPositionStyles()}
      onClick={onClick}
      onMouseEnter={onMouseEnter}
      onMouseLeave={onMouseLeave}
    >
      {getBeaconContent()}
    </div>
  );
}

// // Step definition
// export interface GuideStep {
//   id: string | number;
//   // element?: string | Element | (() => Element); // Keep flexibility
//   pivotSelector?: string;
//   order?: number;
//   description?: React.ReactNode | string;
//   progression?: "elementClick" | "elementHover" | "elementFocus" | "progressButton";
//   onHighlightStarted?: GuideHook<[Element | undefined, GuideStep, GuideAPI]>;
//   onHighlighted?: GuideHook<[Element | undefined, GuideStep, GuideAPI]>;
//   onDeselected?: GuideHook<[Element | undefined, GuideStep, GuideAPI]>;
//   popover?: PopoverConfig;
//   disableActiveInteraction?: boolean; // Keep this option
//   proceedOnHighlightedElementClick?: boolean;
//   configuration?: StepConfigurationType;
// }

// Props for the main <Guide /> component
export interface GuideProps extends GuideConfig {
  steps: StepInterface[]; // Make steps mandatory here
  isActive?: boolean;
  isEditing?: boolean;
  editor?: React.ReactNode;
  tour?: TourInterface;
  startIndex?: number;
  onDismiss?: (stepId?: string) => void;
  onStop?: (stepId?: string) => void; // Callback when guide stops
  onNext?: (stepId?: string) => void; // Callback when guide stops
  rootElement?: HTMLElement;
}

async function findElement(
  selector: string | Element | (() => Element) | undefined,
  ownerDoc: Document = document,
): Promise<Element | null> {
  if (!selector) return null;

  const ownerElement = ownerDoc.defaultView?.Element ?? Element;

  // If selector is already an Element, return it immediately
  if (selector instanceof ownerElement) return selector;

  // If selector is a function, try to execute it immediately
  if (typeof selector === "function") {
    try {
      const element = selector();
      return element instanceof ownerElement ? element : null;
    } catch (e) {
      console.error(`Guide: Function selector threw an error`, e);
      return null;
    }
  }

  // For string selectors, implement retry mechanism
  if (typeof selector === "string") {
    const startTime = Date.now();
    const maxWaitTime = 5000; // 1000ms timeout

    // First try immediately
    try {
      const element = ownerDoc.querySelector(selector);
      if (element) return element;
    } catch (e) {
      console.error(`Guide: Invalid selector "${selector}"`, e);
      return null;
    }

    // If not found immediately, start polling
    return new Promise<Element | null>((resolve) => {
      const checkElement = () => {
        try {
          const element = ownerDoc.querySelector(selector);
          if (element) {
            resolve(element);
            return;
          }
        } catch (e) {
          console.error(`Guide: Invalid selector "${selector}"`, e);
          resolve(null);
          return;
        }

        // Check if we've exceeded the timeout
        if (Date.now() - startTime >= maxWaitTime) {
          resolve(null);
          return;
        }

        // Schedule next check
        setTimeout(checkElement, 50); // Check every 50ms
      };

      checkElement();
    });
  }

  return null;
}

// --- SVG Path Helper ---
// Function to generate the SVG path string for the overlay cutout
function generateStageSvgPathString(
  stage: DOMRect | null,
  padding = 0,
  radius = 0,
  win: Window = window,
): string {
  const windowX = win.innerWidth;
  const windowY = win.innerHeight;

  // If no element, just draw the full overlay covering the viewport
  if (!stage) {
    return `M0,0 H${windowX} V${windowY} H0 Z`; // Ensure Z is uppercase for close path
  }

  const stagePadding = padding;
  const stageRadius = radius;

  const stageWidth = stage.width + stagePadding * 2;
  const stageHeight = stage.height + stagePadding * 2;

  // Prevent glitches when stage is too small for radius
  const limitedRadius = Math.min(stageRadius, stageWidth / 2, stageHeight / 2);

  // No value below 0 allowed + round down
  const normalizedRadius = Math.floor(Math.max(limitedRadius, 0));

  // Use viewport coordinates from elementRect
  const boxX = stage.x - stagePadding;
  const boxY = stage.y - stagePadding;
  const boxWidth = stageWidth;
  const boxHeight = stageHeight;

  // Check for invalid dimensions
  if (boxWidth <= 0 || boxHeight <= 0) {
    console.warn(
      "Guide: Element dimensions result in zero or negative size after padding. Drawing full overlay.",
    );
    return `M0,0 H${windowX} V${windowY} H0 Z`; // Ensure Z is uppercase
  }

  // Adjusted coordinates for the arc commands relative to the box top-left
  const highlightBoxX = boxX + normalizedRadius;
  const highlightBoxY = boxY;
  const highlightBoxWidth = boxWidth - normalizedRadius * 2;
  const highlightBoxHeight = boxHeight - normalizedRadius * 2;

  // Check for invalid dimensions for arcs
  if (highlightBoxWidth < 0 || highlightBoxHeight < 0) {
    console.warn(
      "Guide: Element dimensions too small for radius after padding. Drawing rectangular cutout.",
    );
    // Fallback to rectangular cutout if arcs are not possible
    // Ensure Z is uppercase
    return `M0,0 H${windowX} V${windowY} H0 Z M${boxX},${boxY} V${boxY + boxHeight} H${
      boxX + boxWidth
    } V${boxY} H${boxX} Z`;
  }

  // Path for the outer box covering the viewport (clockwise)
  // Ensure Z is uppercase
  const viewportPath = `M${windowX},0 L0,0 L0,${windowY} L${windowX},${windowY} L${windowX},0 Z`;

  // Path for the inner cutout (clockwise definition, fill-rule handles the hole)
  // Using a multi-line template literal for readability and ensuring valid commands/syntax
  const cutoutPath =
    `M ${highlightBoxX},${highlightBoxY} ` + // Move to top edge start (after radius)
    `h ${highlightBoxWidth} ` + // Horizontal line (top edge)
    `a ${normalizedRadius},${normalizedRadius} 0 0 1 ${normalizedRadius},${normalizedRadius} ` + // Top-right arc
    `v ${highlightBoxHeight} ` + // Vertical line (right edge)
    `a ${normalizedRadius},${normalizedRadius} 0 0 1 -${normalizedRadius},${normalizedRadius} ` + // Bottom-right arc
    `h -${highlightBoxWidth} ` + // Horizontal line (bottom edge)
    `a ${normalizedRadius},${normalizedRadius} 0 0 1 -${normalizedRadius},-${normalizedRadius} ` + // Bottom-left arc
    `v -${highlightBoxHeight} ` + // Vertical line (left edge)
    `a ${normalizedRadius},${normalizedRadius} 0 0 1 ${normalizedRadius},-${normalizedRadius} ` + // Top-left arc
    `z`; // Close path (lowercase z is standard and correct here)

  // Combine both paths, ensuring a space between them
  return `${viewportPath} ${cutoutPath}`;
}

// --- UI Components ---

// Overlay Component (SVG Implementation)
interface OverlayProps {
  elementRect: DOMRect | null;
  onClick?: () => void;
  className?: string;
  background?: string;
  show: boolean;
  color?: string;
  opacity?: number;
  stagePadding?: number;
  stageRadius?: number;
  animate?: boolean; // For potential transitions on the path
  rootElement?: HTMLElement;
  borderColor?: string;
  borderWidth?: number;
}

function Overlay({
  elementRect,
  onClick,
  className = "",
  show,
  background,
  color = "rgb(117, 117, 117)", // Default color
  opacity = 0.28, // Default opacity
  stagePadding = 0,
  stageRadius = 0,
  animate = true, // Use animation by default
  borderColor = "rgba(0,0,0,0)",
  borderWidth = 1,
  rootElement,
}: OverlayProps) {
  const win = rootElement?.ownerDocument?.defaultView ?? window;

  // Use state to manage the path 'd' attribute for potential animation
  const [pathD, setPathD] = useState(() =>
    generateStageSvgPathString(elementRect, stagePadding, stageRadius, win),
  );

  // Update pathD when elementRect, padding, or radius changes
  useEffect(() => {
    const newPathD = generateStageSvgPathString(elementRect, stagePadding, stageRadius, win);
    // Check if path actually changed to prevent unnecessary state updates/re-renders
    setPathD((prevPathD) => (prevPathD === newPathD ? prevPathD : newPathD));
  }, [elementRect, stagePadding, stageRadius, win]);

  if (!show) return null;

  const svgStyle: React.CSSProperties = {
    position: "fixed", // Use fixed position to cover viewport
    top: 0,
    left: 0,
    width: "100%",
    height: "100%",
    zIndex: 9999, // Below popover (10001), above content
    pointerEvents: "none", // Allow clicks to pass through SVG container
    ...(background ? { background } : {}),
  };

  const pathStyle: React.CSSProperties = {
    fill: color,
    opacity: opacity,
    fillRule: "evenodd", // Key for cutout effect
    pointerEvents: onClick ? "auto" : "none",
    // Keep transition for opacity, remove it for 'd'
    transition: animate ? "opacity 0.3s ease" : "none",
    stroke: borderColor,
    strokeWidth: borderWidth,
  };

  // Recalculate viewBox on render to match current window size
  const windowX = win.innerWidth;
  const windowY = win.innerHeight;

  return (
    <svg
      className={"guide-overlay " + className}
      style={svgStyle}
      viewBox={"0 0 " + windowX + " " + windowY}
      // Attributes similar to overlay.ts
      xmlns="http://www.w3.org/2000/svg"
      xmlSpace="preserve"
      version="1.1"
      preserveAspectRatio="xMinYMin slice"
    >
      <path
        d={pathD}
        style={pathStyle}
        // Remove onClick handler from path as pointerEvents is now 'none'
        onClick={(e) => {
          // Ensure the click is directly on the path (overlay) and not propagated from children/cutout area
          if (e.target === e.currentTarget && onClick) {
            onClick();
          }
        }}
      />
    </svg>
  );
}

// Add these constants near other constants
const ARROW_SIZE = 8; // Size of the arrow in pixels
const ARROW_OFFSET = 16; // Offset from the edge

// Update POPOVER_GAP to account for arrow size
const POPOVER_GAP = 8;
const TOTAL_GAP = POPOVER_GAP + ARROW_SIZE * 2; // Total space between element and popover

// Add arrow position calculation helper
function calculateArrowPosition(
  popoverRect: DOMRect,
  elementRect: DOMRect | null,
  side: PopoverConfig["side"] = "bottom",
  align: PopoverConfig["align"] = "start",
  arrowSize: number = ARROW_SIZE,
): React.CSSProperties {
  if (!elementRect) {
    return { display: "none" };
  }

  const baseStyle: React.CSSProperties = {
    position: "absolute",
    width: 0,
    height: 0,
    borderWidth: `${arrowSize}px`,
    borderStyle: "solid",
    borderTopColor: "transparent",
    borderRightColor: "transparent",
    borderBottomColor: "transparent",
    borderLeftColor: "transparent",
  };

  switch (side) {
    case "top":
      return {
        ...baseStyle,
        bottom: -arrowSize * 2,
        borderTopColor: "var(--background-color)", // Match your popover background
        left: calculateHorizontalPosition(popoverRect, align),
      };
    case "bottom":
      return {
        ...baseStyle,
        top: -arrowSize * 2,
        borderBottomColor: "var(--background-color)",
        left: calculateHorizontalPosition(popoverRect, align),
      };
    case "left":
      return {
        ...baseStyle,
        right: -arrowSize * 2,
        borderLeftColor: "var(--background-color)",
        top: calculateVerticalPosition(popoverRect, align),
      };
    case "right":
      return {
        ...baseStyle,
        left: -arrowSize * 2,
        borderRightColor: "var(--background-color)",
        top: calculateVerticalPosition(popoverRect, align),
      };
    default:
      return { display: "none" };
  }
}

function calculateHorizontalPosition(
  popoverRect: DOMRect,
  align: PopoverConfig["align"],
  arrowSize: number = ARROW_SIZE,
): string {
  switch (align) {
    case "start":
      return `${ARROW_OFFSET}px`;
    case "end":
      return `${popoverRect.width - ARROW_OFFSET - arrowSize * 2}px`;
    case "center":
    default:
      return `${(popoverRect.width - arrowSize * 2) / 2}px`;
  }
}

function calculateVerticalPosition(
  popoverRect: DOMRect,
  align: PopoverConfig["align"],
  arrowSize: number = ARROW_SIZE,
): string {
  switch (align) {
    case "start":
      return `${ARROW_OFFSET}px`;
    case "end":
      return `${popoverRect.height - ARROW_OFFSET - arrowSize * 2}px`;
    case "center":
    default:
      return `${(popoverRect.height - arrowSize * 2) / 2}px`;
  }
}

interface PopoverProps {
  config: PopoverConfig;
  tour?: TourInterface;
  step?: StepInterface;
  isEditing?: boolean;
  editor?: React.ReactNode;
  onDismiss?: (stepId?: string) => void;
  elementRect: DOMRect | null;
  show: boolean;
  isFirstStep: boolean;
  isLastStep: boolean;
  currentStepIndex: number;
  totalSteps: number;
  nextBtnText?: string;
  prevBtnText?: string;
  doneBtnText?: string;
  closeBtnText?: string;
  progressText?: string;
  onNext: (stepId?: string) => void;
  onPrev: (stepId?: string) => void;
  onClose: (stepId?: string) => void;
  className?: string;
  animate: boolean;
  hideButtonsForProceed?: boolean;
  referenceElement?: Element | null;
  rootElement?: HTMLElement;
  isTransitioning?: boolean;
  mergedTheme?: StepConfigurationType["theme"];
  animationDirection: Exclude<StepAnimationDirection, "auto">;
  animationSpeed: number;
  renderFooter?: (step?: StepInterface) => React.ReactNode;
}

const VIEWPORT_PADDING = 10;
type PopoverSide = NonNullable<PopoverConfig["side"]>;

function getPopoverSidePriority(side: PopoverSide): PopoverSide[] {
  switch (side) {
    case "top":
      return ["top", "bottom", "right", "left"];
    case "left":
      return ["left", "right", "bottom", "top"];
    case "right":
      return ["right", "left", "bottom", "top"];
    case "bottom":
    default:
      return ["bottom", "top", "right", "left"];
  }
}

function getPopoverAvailableSpace(
  elementRect: DOMRect,
  winWidth: number,
  winHeight: number,
): Record<PopoverSide, number> {
  return {
    top: elementRect.top - VIEWPORT_PADDING,
    bottom: winHeight - elementRect.bottom - VIEWPORT_PADDING,
    left: elementRect.left - VIEWPORT_PADDING,
    right: winWidth - elementRect.right - VIEWPORT_PADDING,
  };
}

function getPopoverRequiredSpace(side: PopoverSide, popoverRect: DOMRect): number {
  return (side === "left" || side === "right" ? popoverRect.width : popoverRect.height) + TOTAL_GAP;
}

function resolvePopoverSide(
  preferredSide: PopoverSide,
  elementRect: DOMRect,
  popoverRect: DOMRect,
  winWidth: number,
  winHeight: number,
): PopoverSide {
  const availableSpace = getPopoverAvailableSpace(elementRect, winWidth, winHeight);
  const prioritizedSides = getPopoverSidePriority(preferredSide);

  let bestSide = preferredSide;
  let smallestOverflow = Number.POSITIVE_INFINITY;

  for (const side of prioritizedSides) {
    const overflow = Math.max(0, getPopoverRequiredSpace(side, popoverRect) - availableSpace[side]);
    if (overflow === 0) {
      return side;
    }
    if (overflow < smallestOverflow) {
      smallestOverflow = overflow;
      bestSide = side;
    }
  }

  return bestSide;
}

function getFixedPopoverPlacement(
  position?: StepConfigurationType["position"],
): React.CSSProperties {
  switch (position) {
    case "bottom-right":
      return {
        top: "auto",
        bottom: "30px",
        right: "30px",
        left: "auto",
      };
    case "top-left":
      return {
        top: "30px",
        left: "30px",
        bottom: "auto",
        right: "auto",
      };
    case "top-right":
      return {
        top: "30px",
        right: "30px",
        bottom: "auto",
        left: "auto",
      };
    case "bottom-left":
      return {
        top: "auto",
        bottom: "30px",
        left: "30px",
        right: "auto",
      };
    case "top":
    case "top-center":
      return {
        top: "30px",
        left: "50%",
        bottom: "auto",
        right: "auto",
      };
    case "bottom-center":
      return {
        top: "auto",
        bottom: "30px",
        left: "50%",
        right: "auto",
      };
    default:
      return {
        top: "50%",
        left: "50%",
        bottom: "auto",
        right: "auto",
      };
  }
}

function getFixedPopoverBaseTranslateValues(position?: StepConfigurationType["position"]) {
  switch (position) {
    case "bottom-right":
      return { x: "20px", y: "20px" };
    case "top-left":
      return { x: "-20px", y: "-20px" };
    case "top-right":
      return { x: "20px", y: "-20px" };
    case "bottom-left":
      return { x: "-20px", y: "20px" };
    case "top":
    case "top-center":
      return { x: "-50%", y: "-20px" };
    case "bottom-center":
      return { x: "-50%", y: "20px" };
    default:
      return { x: "-50%", y: "-50%" };
  }
}

function getFixedPopoverTransform(position?: StepConfigurationType["position"]) {
  const base = getFixedPopoverBaseTranslateValues(position);
  return `translate(${base.x}, ${base.y})`;
}

const SLIDE_OFFSET_PX = 12;

function resolveAnimationDirection(
  direction: StepAnimationDirection,
  popoverSide?: string,
): Exclude<StepAnimationDirection, "auto"> {
  if (direction !== "auto") return direction;
  switch (popoverSide) {
    case "top":
      return "bottom";
    case "left":
      return "right";
    case "right":
      return "left";
    default:
      return "top";
  }
}

function getSlideOffset(resolved: Exclude<StepAnimationDirection, "auto">): string {
  switch (resolved) {
    case "top":
      return `translateY(-${SLIDE_OFFSET_PX}px)`;
    case "bottom":
      return `translateY(${SLIDE_OFFSET_PX}px)`;
    case "left":
      return `translateX(-${SLIDE_OFFSET_PX}px)`;
    case "right":
      return `translateX(${SLIDE_OFFSET_PX}px)`;
  }
}

function Popover({
  config,
  elementRect,
  referenceElement,
  show,
  currentStepIndex,
  totalSteps,
  progressText = "{{current}} of {{total}}",
  onDismiss: _onDismiss,
  isEditing,
  editor,
  step,
  onNext,
  onPrev,
  onClose,
  className = "",
  animate,
  isTransitioning = false,
  mergedTheme,
  tour,
  animationDirection,
  animationSpeed,
  rootElement,
  renderFooter,
}: PopoverProps) {
  const win = rootElement?.ownerDocument?.defaultView ?? window;
  const popoverRef = useRef<HTMLDivElement>(null);
  const [popoverRect, setPopoverRect] = useState<DOMRect | null>(null);
  const [isEntryVisible, setIsEntryVisible] = useState(false);
  const isBanner = step?.configuration?.type === "banner";
  const [autoProceedProgress, setAutoProceedProgress] = useState(0);

  useEffect(() => {
    // Only update the rect if the popover is visible and we have a ref
    if (popoverRef.current && show) {
      // Use a timeout to ensure we don't cause an infinite loop
      // This gives React time to render with current dimensions before measuring again
      const timeoutId = setTimeout(() => {
        setPopoverRect(popoverRef.current!.getBoundingClientRect());
      }, 0);

      return () => clearTimeout(timeoutId);
    } else if (!show) {
      setPopoverRect(null);
    }
    return () => {
      setPopoverRect(null);
    };
  }, [show, elementRect]); // Remove 'config' from dependencies to prevent updates from config changes

  useEffect(() => {
    if (!show) {
      setIsEntryVisible(false);
      return;
    }

    setIsEntryVisible(false);
    const frameId = requestAnimationFrame(() => {
      setIsEntryVisible(true);
    });

    return () => cancelAnimationFrame(frameId);
  }, [show, step?.id, currentStepIndex, step?.configuration?.animationDirection]);

  const defaultStyles = {
    padding: 0,
    ...(mergedTheme?.fontFamily ? { "--guide-font-family": mergedTheme.fontFamily } : {}),
    "--background-color": mergedTheme?.backgroundColor || "#FFF",
    "--background": mergedTheme?.backgroundColor || "#FFF",
    "--text-primary": mergedTheme?.textColor || "#111",
    "--text-color": mergedTheme?.textColor || "#111",
    "--text-secondary": mergedTheme?.secondaryTextColor || "#333",
    "--color-primary": mergedTheme?.brandColor || "#3912e2",
    "--next-button-bg-color": mergedTheme?.nextButtonColor || "#3912e2",
    "--next-button-text-color": mergedTheme?.nextButtonTextColor || "#FFF",
    "--next-button-hover-color": mergedTheme?.nextButtonHoverColor || "#281386",
    "--next-button-radius": `${mergedTheme?.nextButtonRadius || 8}px`,
    "--next-button-border-color": mergedTheme?.nextButtonBorderColor || "#3912e2",
    "--prev-button-bg-color": mergedTheme?.prevButtonColor || "#EEE",
    "--prev-button-text-color": mergedTheme?.prevButtonTextColor || "#111",
    "--prev-button-hover-color": mergedTheme?.prevButtonHoverColor || "#F5F5F5",
    "--prev-button-radius": `${mergedTheme?.prevButtonRadius || 8}px`,
    "--prev-button-border-color": mergedTheme?.prevButtonBorderColor || "#e8e8e8",
    "--close-button-bg-color": mergedTheme?.closeButtonColor || "#EEE",
    "--close-button-text-color": mergedTheme?.closeButtonTextColor || "#111",
    "--close-button-hover-color": mergedTheme?.closeButtonHoverColor || "#F5F5F5",
    "--close-button-radius": `${mergedTheme?.closeButtonRadius || 8}px`,
    "--close-button-shadow": mergedTheme?.closeButtonShadow || "",
    "--prev-button-shadow": mergedTheme?.prevButtonShadow || "",
    "--next-button-shadow": mergedTheme?.nextButtonShadow || "",
    "--close-button-border-color": mergedTheme?.closeButtonBorderColor || "#e8e8e8",
    "--overlay-color": mergedTheme?.overlayColor || "#FFF",
    "--overlay-opacity": (() => {
      const opacity = Number(mergedTheme?.overlayColorOpacity) / 100;
      return isNaN(opacity) ? "100" : String(opacity);
    })(),
    "--border-radius": `${mergedTheme?.borderRadius || 8}px`,
    "--border-color": mergedTheme?.borderColor || "#e8e8e8",
    "--border-width": `${mergedTheme?.borderWidth || 1}px`,
    "--pagination-primary": mergedTheme?.paginationPrimaryColor || "#222",
    "--pagination-secondary": mergedTheme?.paginationSecondaryColor || "#CCC",
    "--box-shadow":
      mergedTheme?.boxShadow ||
      "0 0 #0000, 0 0 #0000, 0 10px 15px -3px rgba(0, 0, 0, .1), 0 4px 6px -4px rgba(0, 0, 0, .1)",
    boxShadow: "var(--box-shadow)",
    background: "var(--background-color)",
    borderRadius: "var(--border-radius)",
    border: "var(--border-width) solid var(--border-color)",
  };

  const { position } = step?.configuration || {};
  const preferredSide: PopoverSide = config.side || "bottom";
  const winWidth = win.innerWidth;
  const winHeight = win.innerHeight;
  const configuredWidth = mergedTheme?.width || 450;
  const popoverWidth = Math.min(configuredWidth, Math.max(0, winWidth - VIEWPORT_PADDING * 2));
  const effectiveSide = useMemo(() => {
    if (!elementRect || !popoverRect) {
      return preferredSide;
    }

    return resolvePopoverSide(preferredSide, elementRect, popoverRect, winWidth, winHeight);
  }, [elementRect, popoverRect, preferredSide, winWidth, winHeight]);

  const popoverStyle = useMemo((): React.CSSProperties => {
    const isPopoverVisible = show && isEntryVisible && !isTransitioning;
    const slideOffset = getSlideOffset(animationDirection);
    const isEntering = !isPopoverVisible && !isTransitioning;
    const durationMs = `${animationSpeed}ms`;

    const baseStyle: React.CSSProperties = {
      position: "absolute",
      zIndex: 10001,
      visibility: show ? "visible" : "hidden",
      opacity: isPopoverVisible ? 1 : 0,
      width: `${popoverWidth}px`,
      maxWidth: `calc(100vw - ${VIEWPORT_PADDING * 2}px)`,
      ...defaultStyles,
      willChange: "opacity, transform",
    };

    if (animate) {
      baseStyle.transitionProperty = "opacity, transform";
      baseStyle.transitionDuration = durationMs;
      baseStyle.transitionTimingFunction = "ease";
      if (isPopoverVisible) {
        baseStyle.transitionDelay = "0.1s";
      }
    }

    if (isBanner) {
      const position = step?.configuration?.position || "top";
      const isBottom = (position as string) === "bottom";
      const isFloating = step?.configuration?.isFloating;

      return {
        ...baseStyle,
        position: "fixed",
        top: isBottom ? "auto" : 0,
        bottom: isBottom ? 0 : "auto",
        left: isFloating ? "10%" : "0",
        right: isFloating ? "10%" : "0",
        width: isFloating ? "80%" : "100%",
        minWidth: isFloating ? "80%" : "100%",
        transform: isEntering ? `translate(0, 0) ${slideOffset}` : "translate(0, 0)",
        zIndex: 10001,
      };
    }

    if (!elementRect) {
      const baseTransform = getFixedPopoverTransform(position);
      return {
        ...baseStyle,
        position: "fixed",
        ...getFixedPopoverPlacement(position),
        opacity: isPopoverVisible ? 1 : 0,
        transform: isEntering ? `${baseTransform} ${slideOffset}` : baseTransform,
      };
    }

    if (!popoverRect) {
      return { ...baseStyle, visibility: "hidden", opacity: 0 };
    }

    const { align = "start" } = config;
    const scrollX = win.scrollX;
    const scrollY = win.scrollY;
    let top = 0;
    let left = 0;

    switch (effectiveSide) {
      case "top":
        top = elementRect.top + scrollY - popoverRect.height - TOTAL_GAP;
        break;
      case "bottom":
        top = elementRect.bottom + scrollY + TOTAL_GAP;
        break;
      case "left":
        left = elementRect.left + scrollX - popoverRect.width - TOTAL_GAP;
        break;
      case "right":
        left = elementRect.right + scrollX + TOTAL_GAP;
        break;
    }

    if (effectiveSide === "top" || effectiveSide === "bottom") {
      switch (align) {
        case "start":
          left = elementRect.left + scrollX;
          break;
        case "center":
          left = elementRect.left + scrollX + elementRect.width / 2 - popoverRect.width / 2;
          break;
        case "end":
          left = elementRect.right + scrollX - popoverRect.width;
          break;
      }
    } else if (effectiveSide === "left" || effectiveSide === "right") {
      switch (align) {
        case "start":
          top = elementRect.top + scrollY;
          break;
        case "center":
          top = elementRect.top + scrollY + elementRect.height / 2 - popoverRect.height / 2;
          break;
        case "end":
          top = elementRect.bottom + scrollY - popoverRect.height;
          break;
      }
    }

    const effectiveTop = top - scrollY;
    const effectiveLeft = left - scrollX;

    if (effectiveLeft < VIEWPORT_PADDING) {
      left = scrollX + VIEWPORT_PADDING;
    } else if (effectiveLeft + popoverRect.width > winWidth - VIEWPORT_PADDING) {
      left = scrollX + winWidth - popoverRect.width - VIEWPORT_PADDING;
    }

    if (effectiveTop < VIEWPORT_PADDING) {
      top = scrollY + VIEWPORT_PADDING;
    } else if (effectiveTop + popoverRect.height > winHeight - VIEWPORT_PADDING) {
      top = scrollY + winHeight - popoverRect.height - VIEWPORT_PADDING;
    }

    return {
      ...baseStyle,
      top: `${top}px`,
      left: `${left}px`,
      transform: isEntering ? slideOffset : undefined,
    };
  }, [
    elementRect,
    popoverRect,
    defaultStyles,
    show,
    isEntryVisible,
    animate,
    config.align,
    effectiveSide,
    isBanner,
    isTransitioning,
    position,
    animationDirection,
    animationSpeed,
    popoverWidth,
    winWidth,
    winHeight,
  ]);

  // Tour-level setting takes precedence: if tour disables it, don't show
  // If tour allows it (true or undefined), then check step-level setting
  const tourAllowsStepCount = tour?.configuration?.showStepCount !== false;
  const stepAllowsStepCount = step?.configuration?.showStepCount !== false;
  const showProgress = tourAllowsStepCount && stepAllowsStepCount && totalSteps > 1;
  const progressType =
    step?.configuration?.progressType || tour?.configuration?.progressType || "bar";

  const actualProgressText = (step?.configuration?.progressText || progressText)
    .replace("{{current}}", `${currentStepIndex + 1}`)
    .replace("{{total}}", `${totalSteps}`);

  const padding = {
    padding: step?.configuration?.theme?.padding
      ? `${step?.configuration?.theme?.padding?.top || "10"}px ${step?.configuration?.theme?.padding?.right || "10"}px ${step?.configuration?.theme?.padding?.bottom || "10"}px ${step?.configuration?.theme?.padding?.left || "10"}px`
      : "12px 16px 0 16px",
    actionPadding: step?.configuration?.theme?.actionPadding
      ? `${step?.configuration?.theme?.actionPadding?.top || "0"}px ${step?.configuration?.theme?.actionPadding?.right || "10"}px ${step?.configuration?.theme?.actionPadding?.bottom || "10"}px ${step?.configuration?.theme?.actionPadding?.left || "10"}px`
      : "12px 16px 16px 16px",
  };

  const buttonPosition = {
    left: "flex-start",
    right: "flex-end",
    center: "center",
  };

  const content = (
    <div
      className={cn("prose prose-sm", !isBanner && "mb-2")}
      style={{ color: "var(--text-color)" }}
    >
      <div dangerouslySetInnerHTML={{ __html: step?.description }} />
      {step?.configuration?.bannerImage && (
        <img
          src={step.configuration.bannerImage}
          alt=""
          className="max-h-[180px] w-full rounded-md border border-subtle object-cover object-top"
          style={{ marginTop: "8px" }}
        />
      )}
    </div>
  );

  const { primaryButton, previousButton, closeButton } = step?.configuration || {};

  const isLastStep = currentStepIndex === totalSteps - 1;

  const handlePrimaryAction = () => {
    if (!primaryButton?.action || primaryButton?.action === "next") {
      onNext(step?.id);
    }
    if (primaryButton?.action === "complete") {
      onClose(step?.id);
    }
    if (primaryButton?.linkUrl) {
      if (primaryButton.linkTarget === "_blank") {
        win.open(primaryButton.linkUrl, "_blank");
      } else {
        win.location.href = primaryButton.linkUrl;
      }
    }
  };

  const primaryAction = (
    <button
      className={cn(
        "step-next flex h-8 cursor-pointer items-center justify-center gap-x-2 rounded-[var(--next-button-radius)] border border-solid border-[var(--next-button-border-color)] bg-[var(--next-button-bg-color)] text-sm text-[var(--next-button-text-color)] transition-all duration-300 hover:bg-[var(--next-button-hover-color)]",
        primaryButton?.icon && primaryButton?.text.length === 0 && "px-1.5",
        primaryButton?.icon && primaryButton?.text.length > 0 && "px-3",
        !primaryButton?.icon && "px-3",
        step?.configuration?.fullSizeCTA && "h-9",
      )}
      style={{
        boxShadow: "var(--next-button-shadow)",
      }}
      type="button"
      onClick={handlePrimaryAction}
    >
      {primaryButton?.text
        ? primaryButton?.text
        : primaryButton?.icon
          ? ""
          : isLastStep
            ? "Done"
            : "Next"}
      {primaryButton?.icon && (
        <span className="flex">{ICONS[primaryButton?.icon as keyof typeof ICONS]}</span>
      )}
    </button>
  );

  const closePopoverButton = (
    <button
      className="guide-popover-close-btn"
      type="button"
      onClick={() => {
        onClose(step?.id);
      }}
    >
      <X className="h-4 w-4" />
    </button>
  );

  const arrowStyle = useMemo(() => {
    if (!popoverRect || !elementRect) {
      return { display: "none" };
    }
    return calculateArrowPosition(
      popoverRect,
      elementRect,
      effectiveSide,
      config.align,
      step?.configuration?.theme?.arrowImageSize,
    );
  }, [
    popoverRect,
    elementRect,
    effectiveSide,
    config.align,
    step?.configuration?.theme?.arrowImageSize,
  ]);

  const { arrowImage, arrowImageSize } = step?.configuration?.theme || {};

  // Determine rotation based on side
  function getArrowRotation(side?: string) {
    switch (side) {
      case "top":
        return "rotate(180deg)";
      case "left":
        return "rotate(0deg)";
      case "right":
        return "rotate(-180deg)";
      case "bottom":
        return "rotate(-120deg)";
      default:
        return "none";
    }
  }

  // Add effect for auto-proceed progress bar
  useEffect(() => {
    if (!step?.configuration?.autoProceed || isEditing || isTransitioning) {
      setAutoProceedProgress(0);
      return;
    }

    const duration = Number(step.configuration.autoProceed) * 1000;
    const startTime = Date.now();

    const updateProgress = () => {
      const now = Date.now();
      const elapsed = now - startTime;
      const progress = Math.min(100, (elapsed / duration) * 100);

      setAutoProceedProgress(progress);

      if (progress < 100) {
        requestAnimationFrame(updateProgress);
      }
    };

    const animationFrame = requestAnimationFrame(updateProgress);
    return () => cancelAnimationFrame(animationFrame);
  }, [step?.configuration?.autoProceed, isEditing, isTransitioning]);

  // Only show footer/buttons when not transitioning
  const showFooter = !isTransitioning;

  return (
    <div ref={popoverRef} className={`guide-popover ${className}`} style={popoverStyle}>
      {mergedTheme?.customCss && <style>{mergedTheme.customCss}</style>}
      {!mergedTheme?.hideArrow && (
        <>
          {arrowImage ? (
            <img
              src={arrowImage}
              alt="arrow"
              style={{
                ...arrowStyle,
                borderWidth: 0,
                borderStyle: "none",
                width: (arrowImageSize || ARROW_SIZE) * 2,
                height: (arrowImageSize || ARROW_SIZE) * 2,
                transform: getArrowRotation(effectiveSide),
                pointerEvents: "none",
                position: "absolute",
                zIndex: 2,
              }}
              className={`guide-popover-arrow-image ${effectiveSide}`}
            />
          ) : (
            <div
              className={`guide-popover-arrow guide-popover-arrow-side-${effectiveSide}`}
              style={arrowStyle}
            />
          )}
        </>
      )}

      <div
        className="guide-popover-header"
        style={{
          display: "flex",
          alignItems: "flex-start",
          justifyContent: "space-between",
          gap: "8px",
          padding: "16px 16px 0 16px",
        }}
      >
        {step?.title && (
          <div className="guide-popover-title" style={{ color: "var(--text-color)", flex: 1 }}>
            {step.title}
          </div>
        )}
        {step?.isClosable && closePopoverButton}
      </div>

      {step?.configuration?.label && (
        <div
          className="guide-popover-label flex items-center gap-1.5 px-[10px] pt-[10px] text-xs font-semibold uppercase tracking-wide"
          style={{ color: "var(--color-primary)" }}
        >
          <span
            className="inline-block h-2 w-2 rounded-full"
            style={{ backgroundColor: "var(--color-primary)" }}
          />
          {step.configuration.label}
        </div>
      )}

      {step?.configuration?.type === "banner" ? (
        <div
          className="guide-popover-banner"
          style={{
            justifyContent: resolveBannerJustifyContent(step?.configuration?.contentJustify),
          }}
        >
          {isEditing ? editor : step?.description && content}
          <div className="actions">{primaryAction}</div>
        </div>
      ) : (
        <div
          className="guide-popover-content editor"
          style={{
            padding: padding.padding,
          }}
        >
          <div className="guide-popover-content-inner">
            {isEditing ? editor : step?.description && content}
          </div>
          {step?.configuration?.showCustomHintText && (
            <div
              className="guide-custom-hint text-sm text-[var(--text-secondary)]"
              dangerouslySetInnerHTML={{ __html: step?.configuration?.customHintText || "" }}
            />
          )}
        </div>
      )}

      {step?.configuration?.type !== "banner" && showFooter && (
        <div className="guide-popover-footer">
          {referenceElement && step?.progression === "elementClick" && !showProgress ? null : (
            <div
              style={{ padding: padding.actionPadding }}
              className="flex w-full items-center justify-between"
            >
              {showProgress && (
                <>
                  {progressType === "bar" ? (
                    <div className="flex items-center gap-[3px]">
                      {Array.from({ length: totalSteps }).map((_, index) => (
                        <span
                          key={index}
                          className={cn(
                            "block h-[4.5px] overflow-hidden rounded-lg transition-transform duration-300",
                            currentStepIndex === index &&
                              "guide-popover-pagination-step-active w-[30px]",
                            currentStepIndex === index &&
                              !(
                                step?.configuration?.showProceedBar &&
                                step?.configuration?.autoProceed &&
                                currentStepIndex === index
                              )
                              ? "bg-[var(--pagination-primary)]"
                              : "bg-[var(--pagination-secondary)]",
                            currentStepIndex !== index && "guide-popover-pagination-step w-[7px]",
                          )}
                        >
                          {step?.configuration?.showProceedBar &&
                          step?.configuration?.autoProceed &&
                          currentStepIndex === index ? (
                            <div
                              style={{
                                height: "100%",
                                width: `${autoProceedProgress}%`,
                                backgroundColor: "var(--pagination-primary)",
                                transition: "none",
                                willChange: "width",
                              }}
                            />
                          ) : null}
                        </span>
                      ))}
                    </div>
                  ) : (
                    <div className="steps-count text-sm text-[var(--secondary-text-color)]">
                      {actualProgressText}
                    </div>
                  )}
                </>
              )}
              {step?.progression === "progressButton" && (
                <div
                  className={cn(
                    "step-action flex flex-grow gap-x-3",
                    !step?.configuration?.fullSizeCTA &&
                      step?.configuration?.progressButtonPosition !== "left"
                      ? "pl-2"
                      : "gap-y-2",
                  )}
                  style={{
                    flexDirection: step?.configuration?.fullSizeCTA ? "column-reverse" : "row",
                    justifyContent: step?.configuration?.progressButtonPosition
                      ? buttonPosition[step.configuration.progressButtonPosition]
                      : "flex-end",
                  }}
                >
                  {/* {showClose && (
                  <button
                    className="h-8 rounded-[var(--prev-button-radius)] bg-[var(--prev-button-bg-color)] px-4 text-sm text-[var(--prev-button-text-color)] hover:bg-[var(--prev-button-hover-color)] dark:bg-[var(--prev-button-bg-color)] dark:text-[var(--prev-button-text-color)]"
                    onClick={onClose}>
                    {actualCloseText}
                  </button>
                )} */}
                  {/* {showPrev && (
                  <button
                    className="h-8 rounded-[var(--prev-button-radius)] bg-[var(--prev-button-bg-color)] px-4 text-sm text-[var(--prev-button-text-color)] hover:bg-[var(--prev-button-hover-color)] dark:bg-[var(--prev-button-bg-color)] dark:text-[var(--prev-button-text-color)]"
                    onClick={onPrev}>
                    {actualPrevText}
                  </button>
                )}
                {step?.progression === "progressButton" && (
                  <button
                    className="h-8 rounded-[var(--next-button-radius)] bg-[var(--next-button-bg-color)] px-4 text-sm text-[var(--next-button-text-color)] hover:bg-[var(--next-button-hover-color)] dark:bg-[var(--next-button-bg-color)] dark:text-[var(--next-button-text-color)]"
                    type="button"
                    onClick={onNext}>
                    {step?.configuration?.progressButtonText}
                  </button>
                )} */}
                  {closeButton?.show && (
                    <button
                      type="button"
                      className={cn(
                        "step-close h-8 cursor-pointer rounded-[var(--close-button-radius)] border border-solid border-[var(--close-button-border-color)] bg-[var(--close-button-bg-color)] px-4 text-sm text-[var(--close-button-text-color)] shadow-[var(--close-button-shadow)] transition-all duration-300 hover:bg-[var(--close-button-hover-color)]",
                        step?.configuration?.fullSizeCTA && "h-9",
                      )}
                      style={{
                        boxShadow: "var(--close-button-shadow)",
                      }}
                      onClick={() => onClose(step?.id)}
                    >
                      {closeButton?.text ? closeButton?.text : "Close"}
                    </button>
                  )}
                  {previousButton?.show && (
                    <button
                      type="button"
                      className={cn(
                        "step-previous flex h-8 cursor-pointer items-center justify-center rounded-[var(--prev-button-radius)] border border-solid border-[var(--prev-button-border-color)] bg-[var(--prev-button-bg-color)] text-sm text-[var(--prev-button-text-color)] shadow-[var(--prev-button-shadow)] transition-all duration-300 hover:bg-[var(--prev-button-hover-color)]",
                        previousButton?.icon && "px-1.5",
                        !previousButton?.icon && "px-3",
                        step?.configuration?.fullSizeCTA && "h-9",
                      )}
                      style={{
                        boxShadow: "var(--prev-button-shadow)",
                      }}
                      onClick={() => onPrev(step?.id)}
                    >
                      {previousButton?.text
                        ? previousButton?.text
                        : previousButton?.icon
                          ? ""
                          : "Previous"}
                      {previousButton?.icon && (
                        <span className="flex">
                          {ICONS[previousButton?.icon as keyof typeof ICONS]}
                        </span>
                      )}
                    </button>
                  )}
                  {primaryAction}
                </div>
              )}
            </div>
          )}
        </div>
      )}
      {renderFooter?.(step)}
    </div>
  );
}

// --- Main Guide Component ---

// Default configuration (can be overridden by props)
const defaultConfig: Partial<GuideConfig> = {
  animate: true,
  allowClose: true,
  overlayClickBehavior: "close",
  keyboardControl: true,
  showProgress: true,
  showButtons: ["next", "previous", "close"],
  doneBtnText: "Done",
  closeBtnText: "Close",
  nextBtnText: "Next",
  prevBtnText: "Previous",
  progressText: "{{current}} of {{total}}",
  stagePadding: 5, // Default padding
  stageRadius: 3, // Default radius
};

export function Guide(props: GuideProps) {
  const {
    steps,
    isActive = false,
    editor,
    isEditing,
    startIndex = 0,
    tour,
    onStop,
    onDismiss,
    rootElement,
    ...restConfig
  } = props;
  const hasScrolledRef = useRef<boolean>(false);
  const [delayActive, setDelayActive] = useState(false);
  const [showStep, setShowStep] = useState(false);

  const config = useMemo(
    (): GuideConfig => ({
      ...defaultConfig,
      ...restConfig,
      steps,
    }),
    [restConfig, steps],
  );

  const [state, setState] = useState<GuideState>({
    activeIndex: null,
    targetElement: null,
    elementRect: null,
    isTransitioning: false,
    isPopoverTransitioning: false,
    isWaitingForElement: true,
  });

  const {
    activeIndex,
    targetElement,
    elementRect,
    isTransitioning,
    isPopoverTransitioning,
    isWaitingForElement,
  } = state;
  const currentStep: StepInterface | undefined =
    activeIndex !== null && steps?.[activeIndex] ? steps[activeIndex] : undefined;
  const rootOwnerDocument = rootElement?.ownerDocument ?? document;
  const rootOwnerWindow = rootOwnerDocument?.defaultView ?? window;

  // Ref to store the requestAnimationFrame ID for debouncing scroll/resize updates
  const rafId = useRef<number | null>(null);

  const guideAPI = useMemo(
    (): GuideAPI => ({ config, state: { activeIndex } }),
    [config, activeIndex],
  );

  // Determine if click on element should proceed
  const shouldProceedOnClick = useMemo(
    () => currentStep?.progression === "elementClick" || false,
    [currentStep],
  );

  // Determine if interaction with the element should be disabled
  const shouldDisableInteraction = useMemo(
    () =>
      // Step-specific disableInteraction overrides global setting for this check
      isEditing ??
      currentStep?.disableActiveInteraction ??
      config.disableActiveInteraction ??
      false,
    [currentStep, config.disableActiveInteraction, isEditing],
  );

  // --- Core Logic Callbacks ---
  const stopTour = useCallback(
    (triggerCallback = true) => {
      const activeElement = state.targetElement;
      const activeStep = currentStep;
      if (config.onDestroyStarted && activeStep)
        config.onDestroyStarted(activeElement ?? undefined, activeStep, guideAPI);

      setState((prev) => ({
        ...prev,
        activeIndex: null,
        targetElement: null,
        elementRect: null,
        isTransitioning: false,
        isPopoverTransitioning: false,
      }));

      if (config.onDeselected && activeStep)
        config.onDeselected(activeElement ?? undefined, activeStep, guideAPI);
      if (config.onDestroyed && activeStep)
        config.onDestroyed(activeElement ?? undefined, activeStep, guideAPI);
      if (triggerCallback && onStop) onStop();
    },
    [config, onStop, currentStep, state.targetElement, guideAPI],
  );

  const startTour = useCallback(() => {
    setState((prev) => ({
      ...prev,
      activeIndex: Math.max(0, Math.min(startIndex, steps.length - 1)),
      isTransitioning: true,
    }));
  }, [startIndex, steps.length]);

  const animationSpeed = tour?.configuration?.animation?.speed || 300;
  const animationEnabled = tour?.configuration?.animation?.enabled !== false;
  const tourAnimationDirection = tour?.configuration?.animation?.direction || "auto";
  const transitionDuration = config.animate && animationEnabled ? animationSpeed : 0;

  const moveToStep = useCallback(
    (index: number) => {
      if (isTransitioning || index < 0 || index >= steps.length) return;
      const previousElement = state.targetElement;
      const previousStep = currentStep;

      const selectStep = () => {
        setState((prev) => ({
          ...prev,
          activeIndex: index,
          isTransitioning: true,
          targetElement: null,
          elementRect: null,
          isPopoverTransitioning: false,
        }));
      };

      if (transitionDuration > 0) {
        setState((prev) => ({
          ...prev,
          isPopoverTransitioning: true,
        }));

        rootOwnerWindow.setTimeout(selectStep, transitionDuration);
      } else {
        selectStep();
      }

      if (config.onDeselected && previousStep)
        config.onDeselected(previousElement ?? undefined, previousStep, guideAPI);
    },
    [
      isTransitioning,
      steps.length,
      config.onDeselected,
      state.targetElement,
      currentStep,
      guideAPI,
      transitionDuration,
      rootOwnerWindow,
    ],
  );

  const handleNext = () => {
    if (activeIndex === null || isTransitioning) return;
    // Check step-specific hook first, then global hook
    const hookHandled = currentStep?.popover?.onNextClick || config.onNextClick;
    if (hookHandled && currentStep) {
      // Ensure currentStep exists for hook call
      hookHandled(targetElement ?? undefined, currentStep, guideAPI);
      return; // Stop further processing if hook handled it
    }

    // Default behavior: move to next step or stop
    if (activeIndex < steps.length - 1) {
      const nextActiveIndex = activeIndex + 1;
      moveToStep(nextActiveIndex);
      // restConfig.trackTourProgress?.(true, currentStep?.id);
      props.onNext?.(currentStep?.id);
    } else {
      // restConfig.trackTourProgress?.(false, currentStep?.id);
      stopTour();
      props.onNext?.(currentStep?.id);
    }

    const nextButtonHref = currentStep?.configuration?.nextButtonHref;
    const nextButtonIsExternal = currentStep?.configuration?.nextButtonIsExternal;

    if (nextButtonHref) {
      if (nextButtonIsExternal) {
        rootOwnerWindow.open(nextButtonHref, "_blank");
      } else {
        rootOwnerWindow.location.href = nextButtonHref;
      }
    }
  };

  const handlePrevious = () => {
    if (activeIndex === null || isTransitioning) return;
    // Check step-specific hook first, then global hook
    const hookHandled = currentStep?.popover?.onPrevClick || config.onPrevClick;
    if (hookHandled && currentStep) {
      // Ensure currentStep exists for hook call
      hookHandled(targetElement ?? undefined, currentStep, guideAPI);
      return; // Stop further processing if hook handled it
    }

    // Default behavior: move to prev step
    if (activeIndex > 0) {
      const prevActiveIndex = activeIndex - 1;
      moveToStep(prevActiveIndex);
      // restConfig.trackTourProgress?.(true, currentStep?.id);
      props.onNext?.(steps[prevActiveIndex].id);
    }
  };

  const handleClose = useCallback(() => {
    if (!isEditing) {
      if (!config.allowClose || activeIndex === null) return;
      const hookHandled = currentStep?.popover?.onCloseClick || config.onCloseClick;
      if (hookHandled) {
        hookHandled(targetElement ?? undefined, currentStep!, guideAPI);
        return;
      }

      onDismiss?.(currentStep?.id);
      stopTour();
    }
  }, [
    config.allowClose,
    activeIndex,
    currentStep,
    config.onCloseClick,
    targetElement,
    stopTour,
    guideAPI,
  ]);

  const handleOverlayClick = useCallback(() => {
    if (activeIndex === null) return;
    if (
      config.overlayClickBehavior === "none" ||
      config.proceedOnHighlightedElementClick === true
    ) {
      return;
    }
    if (config.overlayClickBehavior === "nextStep") handleNext();
    else if (config.overlayClickBehavior === "close" && config.allowClose) handleClose();
  }, [activeIndex, config.overlayClickBehavior, config.allowClose, handleNext, handleClose]);

  // --- Effects ---
  useEffect(() => {
    // Activation/Deactivation
    if (isActive && activeIndex === null) startTour();
    else if (!isActive && activeIndex !== null) stopTour(false);
  }, [isActive, activeIndex, startTour, stopTour]);

  const currentPivotSelector = activeIndex !== null ? steps[activeIndex]?.pivotSelector : undefined;
  const currentCustomPivotSelector =
    activeIndex !== null ? steps[activeIndex]?.configuration?.customPivotSelector : undefined;

  useEffect(() => {
    // Find the target only when the active target changes. While a new target is
    // resolving, keep the current preview visible instead of blinking off.
    if (activeIndex === null) return;
    const step = steps[activeIndex];
    if (!step) {
      stopTour();
      return;
    }
    let cancelled = false;

    const findAndSetElement = async () => {
      setState((prev) => ({
        ...prev,
        isWaitingForElement: !prev.targetElement && !prev.elementRect,
      }));

      const selector = step.pivotSelector || step.configuration?.["customPivotSelector"];
      const element = await findElement(selector, rootOwnerDocument);
      if (cancelled) return;

      setState((prev) => ({
        ...prev,
        targetElement: element,
        isWaitingForElement: false,
      }));

      const hook = step.onHighlightStarted || config.onHighlightStarted;
      if (hook) hook(element ?? undefined, step, guideAPI);
    };

    void findAndSetElement();
    return () => {
      cancelled = true;
    };
  }, [
    activeIndex,
    currentPivotSelector,
    currentCustomPivotSelector,
    rootOwnerDocument,
    steps.length,
  ]);

  useEffect(() => {
    // Calculate rect & trigger highlighted
    if (activeIndex === null) return;

    const step = steps[activeIndex]; // Needed for element check and hook

    // Handle cases where targetElement is not available
    if (!targetElement) {
      if (!step?.pivotSelector && !step?.configuration?.["customPivotSelector"]) {
        // Element-less step
        setState((prev) => {
          if (prev.elementRect !== null || prev.isTransitioning) {
            // Only update if rect exists or transitioning, to clear them
            return { ...prev, elementRect: null, isTransitioning: false };
          }
          return prev; // No change needed
        });
        // Trigger hook even without element/rect
        const hook = step?.onHighlighted || config.onHighlighted;
        if (hook && step) hook(undefined, step, guideAPI);
      } else {
        // Expected element but not found - clear rect if it exists
        setState((prev) => {
          if (prev.elementRect !== null) {
            return { ...prev, elementRect: null };
          }
          return prev; // No change needed
        });
      }
      return; // Exit early if no targetElement
    }

    // --- targetElement exists ---
    const rect = targetElement.getBoundingClientRect();

    // Update state, comparing rounded values for stability
    setState((prev) => {
      const prevRect = prev.elementRect;

      // If we are currently transitioning, we MUST update state
      // to set isTransitioning = false and store the measured rect.
      if (prev.isTransitioning) {
        // Check if the rect is actually different from the one potentially
        // stored *before* the transition started, using rounded comparison.
        // This avoids an unnecessary update if the element hasn't moved.
        const isRectChangedFromLastStable =
          !prevRect ||
          Math.round(prevRect.top) !== Math.round(rect.top) ||
          Math.round(prevRect.left) !== Math.round(rect.left) ||
          Math.round(prevRect.width) !== Math.round(rect.width) ||
          Math.round(prevRect.height) !== Math.round(rect.height);

        // Only return a new object if rect changed or if it's the very first measurement (prevRect is null)
        if (isRectChangedFromLastStable) {
          return { ...prev, elementRect: rect, isTransitioning: false };
        } else {
          // Rect is the same as before transition, just flip the flag
          return { ...prev, isTransitioning: false };
        }
      }

      // If NOT transitioning, only update if rect has changed (rounded comparison)
      // Check if a previous rect exists for comparison
      const hasPrevRect = !!prevRect;
      const isRectChanged =
        !hasPrevRect || // Should generally not happen if not transitioning, but safe check
        Math.round(prevRect.top) !== Math.round(rect.top) ||
        Math.round(prevRect.left) !== Math.round(rect.left) ||
        Math.round(prevRect.width) !== Math.round(rect.width) ||
        Math.round(prevRect.height) !== Math.round(rect.height);

      if (isRectChanged) {
        // Store the original, precise rect object in state
        return { ...prev, elementRect: rect, isTransitioning: false }; // isTransitioning should be false already
      }

      // Otherwise, return the existing state object to prevent re-render loops
      return prev;
    });

    // Scroll into view only once when the element is first highlighted.
    // Skip when rendered inside an iframe preview (rootElement is set).
    if (!hasScrolledRef.current && !rootElement) {
      targetElement.scrollIntoView?.({
        behavior: config.animate ? "smooth" : "auto",
        block: "center",
        inline: "center",
      });
      hasScrolledRef.current = true;
    }

    // Call the highlighted hook
    const hook = step?.onHighlighted || config.onHighlighted;
    if (hook && step) hook(targetElement, step, guideAPI);
  }, [activeIndex, targetElement, config.onHighlighted, config.animate, guideAPI]);

  // Reset scroll flag when activeIndex changes
  useEffect(() => {
    hasScrolledRef.current = false;
  }, [activeIndex]);

  useEffect(() => {
    // ADDED: Listener for scroll and resize to update element position
    if (activeIndex === null || !targetElement) return;

    const updateRect = () => {
      // Cancel previous frame if any
      if (rafId.current) {
        cancelAnimationFrame(rafId.current);
      }

      // Request animation frame for smooth updates
      // Keep requestAnimationFrame for performance, as the main lag is likely the CSS transition
      rafId.current = requestAnimationFrame(() => {
        if (!targetElement) return; // Check again inside frame
        const newRect = targetElement.getBoundingClientRect();

        setState((prev) => {
          // Only update if rect *actually* changed (rounded comparison)
          if (
            prev.elementRect && // Ensure prev.elementRect exists before comparing
            (Math.round(prev.elementRect.top) !== Math.round(newRect.top) ||
              Math.round(prev.elementRect.left) !== Math.round(newRect.left) ||
              Math.round(prev.elementRect.width) !== Math.round(newRect.width) ||
              Math.round(prev.elementRect.height) !== Math.round(newRect.height))
          ) {
            // Update the rect, keep isTransitioning as it was (scroll doesn't end transition)
            return { ...prev, elementRect: newRect };
          } else if (!prev.elementRect && newRect) {
            // Handle the case where elementRect was null initially or element reappeared
            return { ...prev, elementRect: newRect };
          }
          return prev; // No change needed
        });
      });
    };

    rootOwnerWindow.addEventListener("scroll", updateRect, true); // Use capture phase
    rootOwnerWindow.addEventListener("resize", updateRect);

    // Initial call to set position correctly if already scrolled
    updateRect();

    return () => {
      rootOwnerWindow.removeEventListener("scroll", updateRect, true);
      rootOwnerWindow.removeEventListener("resize", updateRect);
      if (rafId.current) {
        cancelAnimationFrame(rafId.current);
      }
    };
    // Re-run effect if the targetElement changes (new step)
  }, [activeIndex, targetElement]);

  useEffect(() => {
    // Keyboard controls
    if (activeIndex === null || !config.keyboardControl) return;

    const handleKeyDown = (e: KeyboardEvent) => {
      if (isEditing) return;
      if (isTransitioning) return;
      if (e.key === "ArrowRight") {
        e.preventDefault();
        if (
          currentStep?.configuration?.type === "pointer" &&
          currentStep?.progression === "elementClick"
        ) {
          return;
        }

        handleNext();
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        handlePrevious();
      } else if (e.key === "Escape") {
        e.preventDefault();
        handleClose();
      }
    };

    rootOwnerDocument.addEventListener("keyup", handleKeyDown, true);
    return () => rootOwnerDocument.removeEventListener("keyup", handleKeyDown, true);
  }, [
    activeIndex,
    config.keyboardControl,
    isTransitioning,
    handleNext,
    handlePrevious,
    handleClose,
    rootOwnerDocument,
  ]);

  useEffect(() => {
    // Body classes
    const bodyClass = config.animate ? "guide-fade" : "guide-simple";
    if (activeIndex !== null) {
      rootOwnerDocument.body.classList.add(bodyClass);
    } else {
      rootOwnerDocument.body.classList.remove("guide-fade", "guide-simple");
    }
    return () => rootOwnerDocument.body.classList.remove("guide-fade", "guide-simple");
  }, [activeIndex, config.animate, rootOwnerDocument]);

  // EFFECT: Add click listener to highlighted element if proceedOnClick is enabled
  useEffect(() => {
    if (
      activeIndex === null ||
      !targetElement ||
      !shouldProceedOnClick ||
      shouldDisableInteraction
    ) {
      return; // Do nothing if tour not active, no element, option disabled, or interaction forbidden
    }

    // Define the handler
    const handleElementClick = () => {
      // Prevent default action and stop propagation to avoid conflicts (e.g., overlay click)
      // event.preventDefault();
      // event.stopPropagation();
      handleNext(); // Trigger the next step action
    };

    targetElement.addEventListener("click", handleElementClick as EventListener, true); // Use capture phase
    if (targetElement instanceof HTMLElement) {
      targetElement.style.cursor = "pointer";
    }

    // Cleanup function
    return () => {
      targetElement.removeEventListener("click", handleElementClick as EventListener, true); // Use capture phase
      if (targetElement instanceof HTMLElement) {
        targetElement.style.cursor = "default";
      }
    };
  }, [activeIndex, targetElement, shouldProceedOnClick, shouldDisableInteraction, handleNext]); // Dependencies

  useEffect(() => {
    // Handle step delay
    if (activeIndex === null) {
      setDelayActive(false);
      return;
    }
    const delay = currentStep?.configuration?.delay;

    if (delay && typeof delay === "number" && delay > 0 && !isEditing) {
      setDelayActive(true);
      const timeout = setTimeout(() => {
        setDelayActive(false);
      }, delay * 1000);
      return () => clearTimeout(timeout);
    } else {
      setDelayActive(false);
    }
  }, [activeIndex, currentStep?.configuration?.delay, isEditing]);

  // Add effect for autoProceed
  useEffect(() => {
    if (
      activeIndex === null ||
      !currentStep?.configuration?.autoProceed ||
      isEditing ||
      isTransitioning
    ) {
      return;
    }

    const autoProceedTimeout = setTimeout(
      () => {
        handleNext();
      },
      Number(currentStep.configuration.autoProceed) * 1000,
    );

    return () => clearTimeout(autoProceedTimeout);
  }, [
    activeIndex,
    currentStep?.configuration?.autoProceed,
    isEditing,
    isTransitioning,
    handleNext,
  ]);

  // Add beacon handlers
  const handleBeaconClick = useCallback(() => {
    if (currentStep?.configuration?.beacon?.showWithStep) {
      startTour();
    }
    setShowStep(true);
  }, [currentStep?.configuration?.beacon?.showWithStep, startTour]);

  const handleBeaconMouseEnter = useCallback(() => {
    setShowStep(true);
  }, [currentStep?.configuration?.beacon?.showWithStep]);

  const handleBeaconMouseLeave = () => {};

  const step = currentStep || steps[activeIndex || 0];

  const mergedTheme = {
    ...(config.fontFamily ? { fontFamily: config.fontFamily } : {}),
    ...tour?.configuration?.theme,
    ...(step?.configuration?.theme?.overrideTheme === true ? step.configuration.theme : {}),
  };

  // --- Rendering ---
  const showUI =
    isEditing ||
    (activeIndex !== null && !isWaitingForElement && !delayActive && !isPopoverTransitioning);
  const currentPopoverConfig = step?.configuration?.popover || {};
  const isBanner = step?.configuration?.type === "banner";
  const shouldShowBeacon = step?.configuration?.beacon?.show;
  const shouldShowStep =
    isEditing ||
    step?.configuration?.beacon?.showWithStep ||
    showStep ||
    !step?.configuration?.beacon;

  return (
    <>
      {!isBanner && shouldShowStep && (
        <Overlay
          show={showUI && !isPopoverTransitioning}
          elementRect={elementRect}
          onClick={handleOverlayClick}
          className={config.overlayClass}
          color={mergedTheme?.overlayColor}
          opacity={(() => {
            const rawValue = mergedTheme?.overlayColorOpacity;
            const opacity = rawValue != null ? Number(rawValue) / 100 : NaN;
            return isNaN(opacity) ? 0.28 : opacity;
          })()}
          stagePadding={config.stagePadding}
          stageRadius={config.stageRadius}
          background={mergedTheme?.overrideOverlayBackground}
          animate={!!config.animate}
          rootElement={rootElement}
        />
      )}
      {shouldShowStep && (
        <Popover
          show={showUI}
          elementRect={elementRect}
          config={currentPopoverConfig}
          className={config.popoverClass}
          isFirstStep={activeIndex === 0}
          isLastStep={activeIndex !== null && activeIndex === steps.length - 1}
          currentStepIndex={activeIndex ?? 0}
          isEditing={isEditing}
          editor={editor}
          step={currentStep}
          totalSteps={tour?.steps?.length || steps.length}
          onNext={handleNext}
          tour={tour}
          onDismiss={onDismiss}
          referenceElement={targetElement}
          onPrev={handlePrevious}
          onClose={handleClose}
          nextBtnText={config.nextBtnText}
          prevBtnText={config.prevBtnText}
          doneBtnText={config.doneBtnText}
          closeBtnText={config.closeBtnText}
          progressText={config.progressText}
          animate={!!config.animate && animationEnabled}
          hideButtonsForProceed={shouldProceedOnClick && !shouldDisableInteraction}
          rootElement={rootElement}
          isTransitioning={isPopoverTransitioning}
          mergedTheme={mergedTheme}
          animationDirection={resolveAnimationDirection(
            currentStep?.configuration?.animationDirection || tourAnimationDirection,
            currentPopoverConfig.side,
          )}
          animationSpeed={animationSpeed}
          renderFooter={config.renderFooter}
        />
      )}
      {shouldShowBeacon && currentStep?.configuration?.beacon && (
        <Beacon
          elementRect={elementRect}
          show={true}
          type={currentStep.configuration.beacon.type}
          position={currentStep.configuration.beacon.position}
          icon={currentStep.configuration.beacon.icon}
          label={currentStep.configuration.beacon.label}
          hotspotInset={currentStep.configuration.beacon.hotspotInset}
          badgeInset={currentStep.configuration.beacon.badgeInset}
          labelInset={currentStep.configuration.beacon.labelInset}
          onClick={handleBeaconClick}
          onMouseEnter={handleBeaconMouseEnter}
          onMouseLeave={handleBeaconMouseLeave}
          defaultStyles={
            {
              "--badge-bg": mergedTheme?.badgeBg || "#777",
              "--badge-text": mergedTheme?.badgeText || "#FFF",
              "--badge-radius": `${mergedTheme?.badgeRadius || 6}px`,
              "--beacon-bg": mergedTheme?.beaconBg || "#3912e2",
            } as React.CSSProperties
          }
        />
      )}
    </>
  );
}
