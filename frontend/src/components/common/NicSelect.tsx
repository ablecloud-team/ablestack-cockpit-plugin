import React from "react";
import { MenuToggle, Select, SelectList, SelectOption } from "@patternfly/react-core";

import type { InventorySelectOption } from "../../services/api/inventory";
import "./nic-select.scss";

interface NicSelectProps {
  id: string;
  options: InventorySelectOption[];
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  isDisabled?: boolean;
}

export default function NicSelect({
  id,
  options,
  value,
  onChange,
  placeholder = options.find((option) => !option.value)?.label ?? "Bridge를 선택하세요",
  isDisabled = false,
}: NicSelectProps) {
  const [isOpen, setIsOpen] = React.useState(false);
  const selected = options.find((option) => option.value && option.value === value);
  const menuId = id + "-options";

  return (
    <Select
      isOpen={isOpen && !isDisabled}
      selected={value}
      isScrollable
      maxMenuHeight="16rem"
      popperProps={{ appendTo: "inline", width: "trigger", preventOverflow: true }}
      shouldFocusFirstItemOnOpen
      shouldFocusToggleOnSelect
      onOpenChange={setIsOpen}
      onSelect={(_event, nextValue) => {
        if (typeof nextValue === "string") onChange(nextValue);
        setIsOpen(false);
      }}
      toggle={(ref) => (
        <MenuToggle
          ref={ref}
          id={id}
          className="ct-nic-select__toggle"
          value={value}
          aria-label={placeholder}
          aria-describedby={selected ? id + "-value" : undefined}
          aria-haspopup="listbox"
          aria-controls={isOpen && !isDisabled ? menuId : undefined}
          isDisabled={isDisabled}
          isExpanded={isOpen && !isDisabled}
          isFullWidth
          onClick={() => setIsOpen((open) => !open)}
        >
          <span id={id + "-value"}>{selected?.label ?? placeholder}</span>
        </MenuToggle>
      )}
    >
      <SelectList id={menuId} aria-label={placeholder}>
        <SelectOption value="">{placeholder}</SelectOption>
        {options.filter((option) => option.value).map((option) => (
          <SelectOption key={option.value} value={option.value}>
            <span className={option.linkState ? `ct-nic-select--${option.linkState}` : undefined}>{option.label}</span>
          </SelectOption>
        ))}
      </SelectList>
    </Select>
  );
}
