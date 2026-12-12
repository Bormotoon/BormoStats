import type React from "react";

export type CSSProperties = {
  [key: string]: string | number | undefined;
};

export type DialogPosition =
  | "default"
  | "center"
  | "bottom-right"
  | "bottom-left"
  | "bottom-center"
  | "top"
  | "top-right"
  | "top-left"
  | "top-center";

export type StepAnimationDirection = "auto" | "top" | "right" | "bottom" | "left";

export type StepConfigurationType = {
  progressButtonText: string;
  showCustomHintText?: boolean;
  customHintText?: string;
  autoProceed?: number | boolean;
  showProceedBar?: boolean;
  progressType?: "text" | "bar";
  progressText?: string;
  fullSizeCTA?: boolean;
  type: "banner" | "pointer" | "dialog" | "announcement";
  contentJustify: "left" | "right" | "justify-between" | "justify-around" | "justify-evenly" | null;
  isFloating?: boolean;
  bannerImage?: string;
  primaryButton?: {
    show?: boolean;
    text: string;
    action: "next" | "complete" | "custom" | "nothing";
    linkUrl?: string;
    linkTarget?: string;
    icon?: string;
  };
  popover?: Partial<PopoverConfig>;
  previousButton?: {
    show?: boolean;
    text: string;
    action: "next" | "prev" | "complete" | "custom" | "nothing";
    linkUrl?: string;
    linkTarget?: string;
    icon?: string;
  };
  closeButton?: {
    show?: boolean;
    text: string;
    action: "next" | "prev" | "complete" | "custom" | "nothing";
    linkUrl?: string;
    linkTarget?: string;
    icon?: string;
  };
  beacon?: {
    show?: boolean;
    showWithStep?: boolean;
    icon?: string;
    type?: "badge" | "hotspot" | "label";
    label?: string;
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
    hotspotInset?: number;
    badgeInset?: number;
    labelInset?: number;
  };
  label?: string;
  showStepCount: boolean;
  customPivotSelector: string;
  isClosable: boolean;
  stepUrlPattern?: string;
  fixedWidth?: string;
  nextButtonHref?: string;
  nextButtonIsExternal?: boolean;
  delay?: number;
  position?: DialogPosition;
  animationDirection?: StepAnimationDirection;
  theme?: {
    overrideTheme?: boolean;
    backgroundColor?: string;
    overlayColor?: string;
    overlayColorOpacity?: number;
    overrideOverlayBackground?: string;
    arrowImage?: string;
    arrowImageSize?: number;
    fontFamily?: string;
    textColor?: string;
    brandColor?: string;
    borderColor?: string;
    secondaryTextColor?: string;
    nextButtonColor?: string;
    nextButtonHoverColor?: string;
    nextButtonTextColor?: string;
    prevButtonColor?: string;
    prevButtonHoverColor?: string;
    prevButtonTextColor?: string;
    nextButtonRadius?: number;
    nextButtonBorderColor?: string;
    customCss?: string;
    hideArrow?: boolean;
    prevButtonRadius?: number;
    prevButtonBorderColor?: string;
    closeButtonColor?: string;
    closeButtonHoverColor?: string;
    closeButtonTextColor?: string;
    closeButtonRadius?: number;
    closeButtonShadow?: string;
    prevButtonShadow?: string;
    nextButtonShadow?: string;
    closeButtonBorderColor?: string;
    paginationPrimaryColor?: string;
    paginationSecondaryColor?: string;
    beaconBg?: string;
    badgeBg?: string;
    badgeText?: string;
    badgeRadius?: number;
    border?: string;
    width?: number;
    borderRadius?: number;
    borderWidth?: number;
    boxShadow?: string;
    padding?: {
      left?: number;
      right?: number;
      top?: number;
      bottom?: number;
    };
    actionPadding?: {
      left?: number;
      right?: number;
      top?: number;
      bottom?: number;
    };
  };
  progressButtonPosition: "center" | "right" | "left";
};

export type TourConfigurationType = {
  type?: "tour" | "slideout" | "banner" | "announcement";
  announcementId?: string;
  showAuthor: boolean;
  showStepCount: boolean;
  theme?: StepConfigurationType["theme"];
  progressType: "text" | "bar";
  animation?: {
    enabled?: boolean;
    direction?: StepAnimationDirection;
    speed?: number;
  };
  targeting?: {
    trigger?: "auto" | "manual";
    frequency?: "once" | "repeat" | "n_times";
    frequencyCount?: number;
    userSegment?: string;
    urlTarget?: "any" | "pattern";
    urlPattern?: string;
    audience?: "all" | "specific";
    overrideDismissed?: boolean;
  };
};

export type AllowedButtons = "next" | "previous" | "close";

export interface GuideAPI {
  config: GuideConfig;
  state: { activeIndex: number | null };
}

export interface GuideState {
  activeIndex: number | null;
  targetElement: Element | null;
  elementRect: DOMRect | null;
  isTransitioning: boolean;
  isPopoverTransitioning: boolean;
  isWaitingForElement: boolean;
}

export interface GuideConfig {
  steps?: StepInterface[];
  animate?: boolean;
  allowClose?: boolean;
  fontFamily?: string;
  overlayClickBehavior?: "close" | "nextStep" | "none" | null;
  onDismiss?: () => void;
  trackTourProgress?: (suspendTour: boolean, stepId?: string | number) => void;

  proceedOnHighlightedElementClick?: boolean;
  overlayColor?: string;
  overlayOpacity?: number;
  smoothScroll?: boolean;
  stagePadding?: number;
  stageRadius?: number;
  disableActiveInteraction?: boolean;
  allowKeyboardControl?: boolean;
  popoverOffset?: number;
  disableButtons?: AllowedButtons[];

  popoverClass?: string;
  highlightClass?: string;
  overlayClass?: string;
  doneBtnText?: string;
  closeBtnText?: string;
  nextBtnText?: string;
  prevBtnText?: string;
  progressText?: string;
  showProgress?: boolean;
  showButtons?: AllowedButtons[];
  keyboardControl?: boolean;

  renderFooter?: (step?: StepInterface) => React.ReactNode;

  onHighlightStarted?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
  onHighlighted?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
  onDeselected?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
  onDestroyStarted?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
  onDestroyed?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
  onNextClick?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
  onPrevClick?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
  onCloseClick?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
}

export type GuideHook<Args extends any[] = [Element | undefined, StepInterface, GuideAPI]> = (
  ...args: Args
) => void;

export interface PopoverConfig {
  side?: "top" | "bottom" | "left" | "right";
  align?: "start" | "center" | "end";
  description?: React.ReactNode;
  showButtons?: AllowedButtons[];
  showProgress?: boolean;
  progressText?: string;
  nextBtnText?: string;
  prevBtnText?: string;
  doneBtnText?: string;
  closeBtnText?: string;
  onNextClick?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
  onPrevClick?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
  onCloseClick?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
}

export interface StepInterface {
  id?: string;
  title?: string;
  description?: any;
  pivotSelector?: string | null;
  order?: number;
  url?: string;
  tourId?: string;
  isClosable?: boolean;
  selectorInvalid?: boolean;
  progression?: "elementClick" | "progressButton";
  configuration?: Partial<StepConfigurationType>;
  popover?: PopoverConfig;
  onHighlightStarted?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
  onHighlighted?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
  onDeselected?: GuideHook<[Element | undefined, StepInterface, GuideAPI]>;
  disableActiveInteraction?: boolean;
  proceedOnHighlightedElementClick?: boolean;
}

export interface TourInterface {
  id: string;
  appUrl?: string;
  title: string;
  description?: string;
  configuration?: Partial<TourConfigurationType>;
  publishedAt?: string;
  steps: StepInterface[];
  state?: "draft" | "published";
  autoLaunch?: boolean;
  isCompleted?: boolean;
}

export type StepContentProps = {
  step: StepInterface;
  handleNext?: () => void;
  stepIndex: number;
  stepsCount: number;
  tour: TourInterface;
  referenceElement?: HTMLElement;
  suspendTour?: () => void;
  isEditing?: boolean;
};

export type PopperOptions = {
  offset: any;
  element: Element;
  fallbackPlacements: string[];
};
