To run ifc-chatbot from scratch (in two PowerShell terminals, or two WSL tabs):
Terminal 1 – Start Ollama
Open a PowerShell terminal and run:


powershell

wsl -e /home/suriya/.local/ollama/bin/ollama serve

Terminal 2 – Start IFC Chatbot
Open another PowerShell terminal and run:


powershell

wsl -e bash -c "cd /mnt/c/Others/Projects/Yatzar/
ifc-chatbot && ~/.ifc-venv/bin/flask --app app run --host 0.0.0.0 --port 5000"

Access the Application
Open the following URL in your browser:

http://localhost:5000

Note: Keep both terminals running while using the application.