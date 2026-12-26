"""Run the actual firmware scheduler/parser with a fake clock and GPIO pins."""
import subprocess
import tempfile
import unittest
from pathlib import Path


class ValveSchedulerFirmwareTests(unittest.TestCase):
    def test_all_seven_outputs_overlap_cancellation_and_invalid_masks(self):
        include = Path(__file__).parents[1] / 'firmware/esp32_s2_actuator/main'
        firmware = (include / 'main.c').read_text()
        # Compile the production state, parser and timer functions. Device tasks
        # and app_main are excluded; the harness never opens a hardware device.
        scheduler = firmware[firmware.index('#define PROTOCOL_VERSION'):firmware.index('static void event_task')]
        commands = firmware[firmware.index('static void handle_command'):firmware.index('static void command_task')]
        harness = r'''
#include <assert.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include "valve_test.h"
typedef int gpio_num_t;
typedef int portMUX_TYPE;
typedef int BaseType_t;
typedef void *QueueHandle_t;
typedef void *SemaphoreHandle_t;
typedef void *gptimer_handle_t;
typedef struct { int unused; } gptimer_alarm_event_data_t;
#define portMUX_INITIALIZER_UNLOCKED 0
#define pdFALSE 0
#define pdTRUE 1
#define portMAX_DELAY 0
#define IRAM_ATTR
#define portENTER_CRITICAL(x) ((void)(x))
#define portEXIT_CRITICAL(x) ((void)(x))
#define portENTER_CRITICAL_ISR(x) ((void)(x))
#define portEXIT_CRITICAL_ISR(x) ((void)(x))
#define xSemaphoreTake(x,y) ((void)(x), (void)(y))
#define xSemaphoreGive(x) ((void)(x))
#define xQueueSendFromISR(q,e,w) ((void)(q), (void)(e), (void)(w))
static uint64_t fake_now;
static unsigned levels[40];
static char reply[512];
static int gpio_set_level(int gpio, unsigned active) { levels[gpio] = active; return 0; }
static int64_t esp_timer_get_time(void) { return fake_now; }
static int capture_printf(const char *format, ...) {
    va_list args; va_start(args,format);
    int result=vsnprintf(reply,sizeof(reply),format,args); va_end(args); return result;
}
#define printf capture_printf
'''
        checks = r'''
static void command(const char *text) {
    char body[512]; snprintf(body,sizeof(body),"%s",text);
    reply[0]=0; handle_command(body);
}
static void tick(uint64_t at) { fake_now=at; timer_alarm(NULL,NULL,NULL); }
static void assert_levels(uint32_t mask) {
    for (unsigned physical=1;physical<=7;physical++)
        assert(levels[physical] == ((mask >> (physical-1)) & 1));
}
int main(void) {
    assert(strcmp(PROTOCOL_VERSION,"beano-actuator-v4-7valve")==0);
    assert(GATE_COUNT==7);
    for (unsigned bit=0;bit<7;bit++) {
        force_all_off(NULL); fake_now=1000000;
        char text[160];
        snprintf(text,sizeof(text),"SCHEDULE,1,%u,%08X,1002000,1052000",bit+1,1u<<bit);
        command(text); assert(strstr(reply,"ACK,1,SCHEDULE,")==reply);
        tick(1001999); assert_levels(0);
        tick(1002000); assert_levels(1u<<bit);
        tick(1051999); assert_levels(1u<<bit);
        tick(1052000); assert_levels(0);
    }
    force_all_off(NULL); fake_now=1000000;
    command("SCHEDULE,2,20,00000080,1002000,1052000"); assert(strstr(reply,"ERR,")==reply);
    command("SCHEDULE,2,20,00000000,1002000,1052000"); assert(strstr(reply,"ERR,")==reply);
    command("SCHEDULE,2,20,00000040,1000100,1050100"); assert(strstr(reply,"ERR,")==reply);
    assert_levels(0);
    command("SCHEDULE,3,30,00000040,1002000,1052000"); assert(strstr(reply,"ACK,")==reply);
    command("SCHEDULE,4,31,00000040,1003000,1053000"); assert(strstr(reply,"ACK,")==reply);
    command("TEST,5"); assert(strstr(reply,"ERR,5,BUSY,")==reply);
    tick(1002000); assert_levels(64);
    tick(1003000); assert(gate_references[6]==2); assert_levels(64);
    tick(1052000); assert(gate_references[6]==1); assert_levels(64);
    command("CANCEL,6,31"); assert(strstr(reply,"ACK,6,CANCEL,")==reply); assert_levels(0);
    command("TEST,7"); assert(strstr(reply,"ACK,7,TEST,")==reply);
    uint64_t start=fake_now;
    for (unsigned bit=0;bit<7;bit++) {
        tick(start+bit*500000); assert_levels(1u<<bit);
        tick(start+bit*500000+50000); assert_levels(0);
    }
    assert(!valve_test.active);
    command("TEST,8"); tick(fake_now); assert_levels(1);
    command("ALL_OFF,9"); assert_levels(0);
    tick(fake_now+1000000); assert_levels(0); assert(!valve_test.active);
}
'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'scheduler.c').write_text(harness + scheduler + commands + checks)
            subprocess.run(['cc', '-std=c11', '-D_POSIX_C_SOURCE=200809L', '-Wall', '-Wextra', '-Werror',
                            '-Wno-unused-function', '-I', str(include),
                            str(root / 'scheduler.c'), '-o', str(root / 'scheduler')], check=True)
            subprocess.run([str(root / 'scheduler')], check=True)
