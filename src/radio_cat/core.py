#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Yaesu hidden CAT"""
from __future__ import annotations

# ------------------------------------------------------------------ 通用应用常量
APP_TITLE = "Yaesu hidden CAT"
APP_VERSION = "v2.0"
BACKUP_FORMAT = "yaesu-full-backup"
BACKUP_VERSION = 1


# ------------------------------------------------------- 按钮悬浮说明
# 键为按钮文字（唯一者）。重复文字（如多处“发送”）改为在创建处单独绑定。
BUTTON_TIPS = {
    "core.label.cancel_task": "core.tip.cancel_the_running_long_task",
    "core.label.refresh": "core.tip.re_enumerate_serial_ports_and_refresh_the_list",
    "core.label.open": "core.tip.open_the_selected_serial_port_and_try_to_connect",
    "core.label.close": "core.tip.disconnect_the_current_serial_connection",
    "core.label.read_device_version": "core.tip.send_ve_plus_the_profile_s_magic_string_to_read_",
    "core.label.read_device_identity": "core.tip.send_id_to_read_and_show_the_actual_cat_id_profi",
    "core.label.read_maintenance_data": "core.tip.send_fd00_x_to_read_maintenance_data_for_channel",
    "core.label.write_maintenance_data_advanced": "core.tip.send_fd0020_8hex_to_write_maintenance_data_write",
    "core.label.read_all_slots": "core.tip.send_km1_kmn_to_read_every_cw_message_slot",
    "core.label.write_selected_slot": "core.tip.send_km_slot_text_to_write_the_selected_slot_up_",
    "core.label.clear_selected_slot": "core.tip.write_firmware_terminator_0x7d_count_0_to_the_se",
    "core.label.write_modified_slots": "core.tip.write_only_slots_whose_input_differs_from_the_la",
    "core.label.read_remaining_buffer": "core.tip.send_kt_to_read_the_remaining_space_in_the_cw_si",
    "core.label.write_single_text": "core.tip.send_kt1_text_to_write_the_cw_single_text_buffer",
    "core.label.clear_single_text": "core.tip.send_kt0_to_clear_the_cw_single_text_buffer",
    "core.label.ek_trigger": "core.tip.send_ek_to_trigger_a_maintenance_operation_usual",
    "core.label.advanced_frequency_offset_trim": "core.tip.send_eo_a_sign_b_ddd_for_frequency_offset_trim",
    "core.label.jp_read_current_prefix": "core.tip.send_the_current_jp_prefix_to_read_startup_servi",
    "core.label.jp_write": "core.tip.generate_the_complementary_word_from_the_16_bit_",
    "core.label.e0_read": "core.tip.send_e0_to_read_diagnostic_data_of_the_configure",
    "core.label.e8_read": "core.tip.send_e8_to_read_a_dump_of_the_configured_length",
    "core.label.spard_read": "core.tip.sp_frame_ard_read_the_settings_table_declared_by",
    "SPM TR": "core.tip.sp_frame_mtr_read_meter_temperature_measurements",
    "SPM T2": "core.tip.sp_frame_mt2_read_another_set_of_measurements",
    "core.label.spawe_write_enable": "core.tip.sp_frame_awe_enable_settings_table_writes",
    "core.label.spacl_clear": "core.tip.sp_frame_acl_clear_the_settings_table_destructiv",
    "SPAET": "core.tip.sp_frame_aet_settings_table_related_operation_re",
    "core.label.spsdr_read": "core.tip.send_spsdr_to_read_an_sdr_data_frame",
    "core.label.enter_service_mode": "core.tip.send_the_service_mode_command_defined_by_the_cur",
    "core.label.read_region_bands": "core.tip.read_the_region_code_via_jp_and_show_the_tx_band",
    "core.label.write_region_reboots": "core.tip.write_the_region_code_via_jp_rebuilds_region_set",
    "core.label.read_config": "core.tip.read_the_config_bytes_defined_by_the_profile_and",
    "core.label.write_power_bands": "core.tip.write_the_power_level_band_combination_and_exp_b",
    "core.label.read_flags": "core.tip.read_the_power_level_byte_declared_by_the_curren",
    "core.label.write_level": "core.tip.write_the_selected_level_to_fram_and_read_it_bac",
    "core.label.send_to_submodule": "core.tip.forward_the_selected_field_and_value_through_pro",
    "core.label.read_field": "core.tip.read_the_selected_field_using_the_submodule_s_co",
    "core.label.forward_send": "core.tip.forward_the_payload_as_is_to_the_submodule_using",
    "core.label.send_custom": "core.tip.forward_the_full_frame_from_the_bottom_input_box",
    "core.label.read_range": "core.tip.read_external_fram_by_start_end_address_with_spr",
    "core.label.write_table": "core.tip.write_changed_values_from_the_table_back_to_fram",
    "core.label.read_all_skip_reserved": "core.tip.read_the_fram_defined_by_the_current_profile_ski",
    "core.label.full_dump_including_reserved": "core.tip.read_the_full_external_fram_including_reserved_a",
    "core.label.import_ti_txt": "core.tip.import_addressed_ti_txt_and_fill_by_file_address",
    "core.label.export_ti_txt": "core.tip.export_contiguous_read_ranges_from_the_table_as_",
    "core.label.read_2_bytes": "core.tip.read_2_bytes_within_the_configured_address_range",
    "core.label.write_2_bytes": "core.tip.write_2_bytes_to_an_external_fram_address_with_s",
    "core.label.read_1_byte": "core.tip.read_the_fram_address_defined_by_the_profile_usi",
    "core.label.write_1_byte": "core.tip.write_1_byte_to_a_fram_address_with_spw_confirma",
    "core.label.read_full_table_spr": "core.tip.read_the_service_table_fram_range_directly_with_",
    "core.label.spard_full_table": "core.tip.read_the_full_table_with_spard_according_to_the_",
    "core.label.read_selected_item": "core.tip.read_the_fram_byte_for_the_selected_service_menu",
    "core.label.write_selected_item_fram_value": "core.tip.write_fram_0x000a_n_with_spw_service_mode_is_not",
    "core.label.spn_write_item_number": "core.tip.write_service_menu_item_number_n_h8_service_mode",
    "core.label.spn_read_item_number": "core.tip.read_the_current_service_menu_item_number_h8",
    "core.label.spn_write_value_by_index": "core.tip.write_the_service_item_value_by_index_n_1_index_",
    "core.label.spn_read_value_by_index": "core.tip.read_the_service_item_value_by_index_n_1_index_m",
    "core.label.save_after_spn_write": "core.tip.use_the_configured_save_method_save_directly_or_",
    "core.label.spaet_apply_special_item": "core.tip.send_spaet_only_special_header_items_succeed_ord",
    "core.label.service_mode_entry": "core.tip.send_the_service_mode_command_defined_by_the_cur_2",
    "core.label.read_all_pe": "core.tip.enumerate_the_configured_pe_selectors_read_each_",
    "core.label.read_selected": "core.tip.read_the_raw_response_for_the_current_pe_selecto",
    "core.label.write_selected": "core.tip.write_parametric_equalization_as_pe_selector_3_d",
    "core.label.back_up_selected_items_json": "core.tip.collect_data_for_the_checked_items_and_write_a_j",
    "core.label.load_backup_and_preview": "core.tip.open_a_json_backup_verify_it_and_preview_it",
    "core.label.restore_settings_table_dangerous": "core.tip.write_the_loaded_backup_s_settings_table_back_by",
    "core.label.restore_external_fram_extremely_dangerous": "core.tip.write_external_fram_data_from_the_backup_s_mem_f",
    "core.label.build_raw_box": "core.tip.compute_the_checksum_for_body_append_build_a_com",
    "core.label.read_only": "core.tip.do_not_send_data_only_read_the_specified_number_",
    "core.label.clear_log": "core.tip.clear_the_terminal_tab_s_displayed_log",
}

BACKUP_ITEM_TIPS = {
    "ve": "core.backup.collect_the_version_id_strings",
    "fd": "core.backup.collect_channels_fd000_001_002",
    "kt": "core.backup.collect_cw_text_buffer_status",
    "pe": "core.backup.collect_pe_readings_configured_for_the_current_m",
    "table": "core.backup.collect_the_service_table_fram_range_with_spr",
    "spard": "core.backup.collect_the_spard_full_table_response_service_mo",
    "e0": "core.backup.collect_a_diagnostic_frame_of_the_configured_len",
    "e8": "core.backup.collect_a_dump_of_the_configured_length",
    "jp": "core.backup.collect_jp_parameters_of_the_length_configured_f",
    "mem": "core.backup.collect_external_fram_address_by_address_with_sp",
}


class ToolTip:
    """轻量悬浮提示；text 为函数时按鼠标位置动态生成，否则使用固定文本。"""

    def __init__(self, widget, text, delay=420, wraplength=640):
        self.widget, self.text, self.delay, self.wraplength = widget, text, delay, wraplength
        self.dynamic = callable(text)
        self.tip = self.label = self._id = self._current = None
        self._x = self._y = 0
        widget.bind("<Motion>" if self.dynamic else "<Enter>", self._motion, add="+")
        for seq in ("<Leave>", "<ButtonPress>", "<MouseWheel>"):
            widget.bind(seq, self._hide, add="+")

    def _motion(self, event=None):
        if event is not None:
            self._x, self._y = event.x_root, event.y_root
        try:
            text = self.text(event) if self.dynamic else self.text
        except Exception:
            text = None
        if not text:
            self._hide()
            return
        if text != self._current:
            self._current = text
            self._cancel()
            try:
                self._id = self.widget.after(self.delay, self._show)
            except Exception:
                self._id = None
        elif self.tip is not None:
            self._place()
            self.label.configure(text=text)

    def _cancel(self):
        if self._id is not None:
            try:
                self.widget.after_cancel(self._id)
            except Exception:
                pass
            self._id = None

    def _place(self):
        if self.tip is not None:
            try:
                self.tip.wm_geometry(f"+{self._x + 16}+{self._y + 14}")
            except Exception:
                pass

    def _show(self):
        if self.tip is not None or not self._current:
            return
        try:
            import tkinter as tk
            self.tip = tw = tk.Toplevel(self.widget)
            tw.wm_overrideredirect(True)
            self.label = tk.Label(
                tw, text=self._current, justify="left", background="#FBFBF2",
                relief="solid", borderwidth=1, wraplength=self.wraplength, font=("", 9))
            self.label.pack()
            self._place()
        except Exception:
            self._hide()

    def _hide(self, _event=None):
        self._cancel()
        self._current = None
        if self.tip is not None:
            try:
                self.tip.destroy()
            except Exception:
                pass
            self.tip = None
            self.label = None
