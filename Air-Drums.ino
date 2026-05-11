void setup() {
  pinMode(13, OUTPUT);  // pin 13 is the built-in LED
}

void loop() {
  digitalWrite(13, HIGH);  // LED on
  delay(1000);              // wait 1 second
  digitalWrite(13, LOW);   // LED off
  delay(1000);              // wait 1 second
}