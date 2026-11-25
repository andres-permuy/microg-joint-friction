#include <Arduino.h>

// Starter firmware for USB command/response testing only.
// No motor outputs, controller enables or sensor pins are configured.

void setup()
{
    Serial.begin(115200);
}

void loop()
{
    if (Serial.available() > 0)
    {
        String command = Serial.readStringUntil('\n');
        command.trim();

        // Add new command handlers here as the experiment develops.
        if (command == "PING")
        {
            Serial.println("PONG");
        }
        else if (command == "STATUS")
        {
            Serial.println("TEENSY_OK");
        }
        else
        {
            Serial.println("UNKNOWN_COMMAND");
        }
    }
}
