#!/usr/bin/env python3
import sys, time

# Leer cabecera AGI hasta línea en blanco
while True:
    line = sys.stdin.readline()
    if not line or line.strip() == "":
        break

def agi_cmd(cmd):
    sys.stdout.write(cmd + "\n")
    sys.stdout.flush()
    return sys.stdin.readline().strip()

# VERBOSE de prueba
agi_cmd('VERBOSE "hello_min.py: AGI up" 1')

# Responder Answer y beep con aplicaciones de Asterisk
agi_cmd('ANSWER')
agi_cmd('EXEC Playback beep')

agi_cmd('VERBOSE "hello_min.py: done" 1')
