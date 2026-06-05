% --- PROGRAM TUNING PID INTERAKTIF (METODE MATLAB APP) ---
clc;
clear;

% 1. Masukkan Parameter Motor Asli Milikmu
Km = 0.3625;    % Gain Sistem Motor
Tm = 0.1459;    % Konstanta Waktu Mekanik

% 2. Membentuk Persamaan Matematika
num = [Km];
den = [Tm  1  0];
G_posisi = tf(num, den);

% 3. Menampilkan Fungsi Alih Terbuka (Plant) ke Command Window
disp('Fungsi Alih Lingkar Terbuka (Plant Motor):');
G_posisi

% 4. Memanggil GUI PID Tuner secara Otomatis
disp('Membuka aplikasi PID Tuner... Silakan tunggu.');
pidTuner(G_posisi, 'PID');