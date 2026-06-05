import time
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from scipy.optimize import curve_fit
from labjack_unified.devices import LabJackU6, LabJackT7

class MotorCharacterization:
    def __init__(self):
        # Inisialisasi LabJack
        self.lj = LabJackT7()
        
        # Konfigurasi LabJack
        if isinstance(self.lj, LabJackU6):
            self.lj.set_pwm_quad()
        elif isinstance(self.lj, LabJackT7):
            self.lj.set_pwm(dirport1='DAC')
            self.lj.set_quadrature()
        else:
            raise RuntimeError("LabJack U3 does not support this feature.")
        
        # Parameter encoder
        self.ppr = 8 * 310  # Pulsa per putaran encoder
        
        # Data storage
        self.test_results = []
        
    def exponential_response(self, t, steady_state, tau, delay=0):
        """Model respons eksponensial untuk fitting Tm"""
        return steady_state * (1 - np.exp(-(t - delay) / tau))
    
    def test_single_duty_cycle(self, duty_cycle, direction='CW', test_duration=3.0):
        """
        Test motor dengan satu nilai duty cycle untuk menentukan Km dan Tm
        
        Parameters:
        - duty_cycle: Nilai duty cycle (0-100%)
        - direction: Arah rotasi ('CW' atau 'CCW')
        - test_duration: Durasi test dalam detik
        """
        print(f"\nTesting Duty Cycle: {duty_cycle}% - Direction: {direction}")
        
        # Reset data arrays
        t_data = []
        rps_data = []
        rpm_data = []
        voltage_data = []
        
        # Hitung tegangan berdasarkan duty cycle (asumsi Vmax = 12V)
        voltage = (duty_cycle / 100) * 12.0
        
        # Reset encoder
        initial_encoder_count = self.lj.get_counter()
        
        # Mulai pengujian
        tstart = time.perf_counter()
        prev_encoder_count = initial_encoder_count
        prev_time = 0
        
        # Set PWM sesuai arah
        pwm_value = duty_cycle if direction == 'CW' else -duty_cycle
        self.lj.set_dutycycle(value1=pwm_value)
        
        # Pengambilan data
        while True:
            tcurr = time.perf_counter() - tstart
            
            if tcurr >= test_duration:
                break
            
            # Baca encoder
            current_encoder_count = self.lj.get_counter()
            encoder_diff = current_encoder_count - prev_encoder_count
            
            # Hitung RPS dan RPM
            if tcurr - prev_time > 0:
                rps = abs((encoder_diff / self.ppr) / (tcurr - prev_time))  # Rotasi per detik
                rpm = rps * 60  # Konversi ke RPM untuk display
            else:
                rps = 0
                rpm = 0
            
            # Simpan data
            t_data.append(tcurr)
            rps_data.append(rps)
            rpm_data.append(rpm)
            voltage_data.append(voltage)
            
            prev_encoder_count = current_encoder_count
            prev_time = tcurr
            
            time.sleep(0.01)  # Sampling rate 100Hz
        
        # Stop motor
        self.lj.set_dutycycle(value1=0)
        time.sleep(0.5)  # Tunggu motor berhenti
        
        # Analisis data untuk mendapatkan Km dan Tm
        km, tm = self.analyze_response(t_data, rps_data, rpm_data, voltage)
        
        # Simpan hasil
        result = {
            'duty_cycle': duty_cycle,
            'direction': direction,
            'voltage': voltage,
            'steady_state_rps': np.mean(rps_data[-10:]),  # Rata-rata 10 data terakhir (RPS)
            'steady_state_rpm': np.mean(rpm_data[-10:]),  # Rata-rata 10 data terakhir (RPM)
            'km': km,
            'tm': tm,
            't_data': t_data,
            'rps_data': rps_data,
            'rpm_data': rpm_data
        }
        
        self.test_results.append(result)
        
        print(f"Steady State RPS: {result['steady_state_rps']:.3f}")
        print(f"Steady State RPM: {result['steady_state_rpm']:.3f}")
        print(f"Km: {km:.3f} rps/volt")
        print(f"Tm: {tm:.3f} s")
        
        return result
    
    def analyze_response(self, t_data, rps_data, rpm_data, voltage):
        """
        Analisis respons motor untuk mendapatkan Km dan Tm
        """
        t_array = np.array(t_data)
        rps_array = np.array(rps_data)
        rpm_array = np.array(rpm_data)
        
        # Smooth data menggunakan moving average
        window_size = 5
        if len(rps_array) >= window_size:
            rps_smooth = np.convolve(rps_array, np.ones(window_size)/window_size, mode='valid')
            rpm_smooth = np.convolve(rpm_array, np.ones(window_size)/window_size, mode='valid')
            t_smooth = t_array[window_size-1:]
        else:
            rps_smooth = rps_array
            rpm_smooth = rpm_array
            t_smooth = t_array
        
        # Estimasi steady state (rata-rata 20% data terakhir)
        steady_state_rps = np.mean(rps_smooth[-max(1, len(rps_smooth)//5):])
        
        # Hitung Km (Konstanta Motor) dalam rps/volt
        km = steady_state_rps / voltage if voltage > 0 else 0
        
        # Fitting untuk mendapatkan Tm (Time constant) menggunakan data RPS
        try:
            # Initial guess untuk parameters
            initial_guess = [steady_state_rps, 0.3, 0.1]  # [steady_state, tau, delay]
            
            # Curve fitting
            popt, _ = curve_fit(
                self.exponential_response, 
                t_smooth, 
                rps_smooth, 
                p0=initial_guess,
                maxfev=2000,
                bounds=([0, 0.01, 0], [np.inf, 2.0, 1.0])
            )
            
            tm = popt[1]  # Time constant
            
        except Exception as e:
            print(f"Curve fitting failed: {e}")
            # Fallback: estimasi Tm dari 63% steady state
            target_rps = 0.632 * steady_state_rps
            try:
                idx_63 = np.where(rps_smooth >= target_rps)[0][0]
                tm = t_smooth[idx_63]
            except:
                tm = 0.3  # Default value
        
        return km, tm
    
    def run_full_characterization(self):
        """
        Jalankan karakterisasi lengkap dengan berbagai duty cycle
        """
        # Duty cycle untuk pengujian
        duty_cycles_cw = [25, 40, 55, 70, 85, 100]
        duty_cycles_ccw = [25, 40, 55, 70, 85, 100]
        
        print("=== KARAKTERISASI MOTOR DC ===")
        print("Memulai pengujian untuk menentukan Km dan Tm...")
        
        # Test CW (Clockwise)
        print("\n--- PENGUJIAN SEARAH JARUM JAM (CW) ---")
        for duty in duty_cycles_cw:
            self.test_single_duty_cycle(duty, 'CW')
            time.sleep(2)  # Jeda antar test
        
        # Test CCW (Counter Clockwise)
        print("\n--- PENGUJIAN BERLAWANAN JARUM JAM (CCW) ---")
        for duty in duty_cycles_ccw:
            self.test_single_duty_cycle(duty, 'CCW')
            time.sleep(2)  # Jeda antar test
        
        # Analisis dan simpan hasil
        self.save_results()
        self.plot_results()
        
    def save_results(self):
        """
        Simpan hasil karakterisasi ke file Excel
        """
        # Siapkan data untuk DataFrame
        data = []
        for result in self.test_results:
            data.append({
                'Duty Cycle (%)': result['duty_cycle'],
                'Direction': result['direction'],
                'Voltage (V)': result['voltage'],
                'Steady State RPS': result['steady_state_rps'],
                'Steady State RPM': result['steady_state_rpm'],
                'Km (rps/volt)': result['km'],
                'Tm (s)': result['tm']
            })
        
        # Buat DataFrame dan simpan
        df = pd.DataFrame(data)
        
        # Coba simpan ke Excel, jika gagal gunakan CSV dengan timestamp
        import datetime
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        
        try:
            excel_filename = f"motor_characterization_results_{timestamp}.xlsx"
            df.to_excel(excel_filename, index=False, engine="openpyxl")
            filename = excel_filename
        except (ImportError, PermissionError) as e:
            csv_filename = f"motor_characterization_results_{timestamp}.csv"
            df.to_csv(csv_filename, index=False)
            filename = csv_filename
            if isinstance(e, ImportError):
                print("openpyxl tidak tersedia, menyimpan ke CSV sebagai gantinya")
            else:
                print("File Excel tidak dapat ditulis (mungkin sedang terbuka), menyimpan ke CSV sebagai gantinya")
        
        # Buat summary statistics
        summary_data = []
        
        # Pisahkan data CW dan CCW
        cw_results = [r for r in self.test_results if r['direction'] == 'CW']
        ccw_results = [r for r in self.test_results if r['direction'] == 'CCW']
        
        if cw_results:
            km_cw_mean = np.mean([r['km'] for r in cw_results])
            tm_cw_mean = np.mean([r['tm'] for r in cw_results])
            summary_data.append(['CW Average', '', '', '', '', km_cw_mean, tm_cw_mean])
        
        if ccw_results:
            km_ccw_mean = np.mean([r['km'] for r in ccw_results])
            tm_ccw_mean = np.mean([r['tm'] for r in ccw_results])
            summary_data.append(['CCW Average', '', '', '', '', km_ccw_mean, tm_ccw_mean])
        
        # Tambahkan summary ke DataFrame
        if summary_data:
            summary_df = pd.DataFrame(summary_data, columns=['Duty Cycle (%)', 'Direction', 'Voltage (V)', 'Steady State RPS', 'Steady State RPM', 'Km (rps/volt)', 'Tm (s)'])
            df_combined = pd.concat([df, summary_df], ignore_index=True)
            
            try:
                excel_filename = f"motor_characterization_results_{timestamp}.xlsx"
                df_combined.to_excel(excel_filename, index=False, engine="openpyxl")
                filename = excel_filename
            except (ImportError, PermissionError) as e:
                csv_filename = f"motor_characterization_results_{timestamp}.csv"
                df_combined.to_csv(csv_filename, index=False)
                filename = csv_filename
        
        print(f"\nHasil karakterisasi disimpan ke '{filename}'")
        
        # Print summary
        print("\n=== RINGKASAN HASIL ===")
        if cw_results:
            print(f"CW - Km rata-rata: {km_cw_mean:.3f} rps/volt")
            print(f"CW - Tm rata-rata: {tm_cw_mean:.3f} s")
        if ccw_results:
            print(f"CCW - Km rata-rata: {km_ccw_mean:.3f} rps/volt")
            print(f"CCW - Tm rata-rata: {tm_ccw_mean:.3f} s")
    
    def plot_results(self):
        """
        Plot hasil karakterisasi
        """
        fig, ((ax1, ax2), (ax3, ax4)) = plt.subplots(2, 2, figsize=(12, 10))
        
        # Pisahkan data CW dan CCW
        cw_results = [r for r in self.test_results if r['direction'] == 'CW']
        ccw_results = [r for r in self.test_results if r['direction'] == 'CCW']
        
        # Plot 1: Km vs Duty Cycle
        if cw_results:
            cw_duty = [r['duty_cycle'] for r in cw_results]
            cw_km = [r['km'] for r in cw_results]
            ax1.plot(cw_duty, cw_km, 'bo-', label='CW')
        
        if ccw_results:
            ccw_duty = [r['duty_cycle'] for r in ccw_results]
            ccw_km = [r['km'] for r in ccw_results]
            ax1.plot(ccw_duty, ccw_km, 'ro-', label='CCW')
        
        ax1.set_xlabel('Duty Cycle (%)')
        ax1.set_ylabel('Km (rps/volt)')
        ax1.set_title('Motor Constant (Km) vs Duty Cycle')
        ax1.legend()
        ax1.grid(True)
        
        # Plot 2: Tm vs Duty Cycle
        if cw_results:
            cw_tm = [r['tm'] for r in cw_results]
            ax2.plot(cw_duty, cw_tm, 'bo-', label='CW')
        
        if ccw_results:
            ccw_tm = [r['tm'] for r in ccw_results]
            ax2.plot(ccw_duty, ccw_tm, 'ro-', label='CCW')
        
        ax2.set_xlabel('Duty Cycle (%)')
        ax2.set_ylabel('Tm (s)')
        ax2.set_title('Time Constant (Tm) vs Duty Cycle')
        ax2.legend()
        ax2.grid(True)
        
        # Plot 3: RPM vs Voltage
        if cw_results:
            cw_voltage = [r['voltage'] for r in cw_results]
            cw_rpm = [r['steady_state_rpm'] for r in cw_results]
            ax3.plot(cw_voltage, cw_rpm, 'bo-', label='CW')
        
        if ccw_results:
            ccw_voltage = [r['voltage'] for r in ccw_results]
            ccw_rpm = [r['steady_state_rpm'] for r in ccw_results]
            ax3.plot(ccw_voltage, ccw_rpm, 'ro-', label='CCW')
        
        ax3.set_xlabel('Voltage (V)')
        ax3.set_ylabel('Steady State RPM')
        ax3.set_title('RPM vs Voltage')
        ax3.legend()
        ax3.grid(True)
        
        # Plot 4: Sample time response (RPS)
        if self.test_results:
            sample_result = self.test_results[-1]  # Ambil hasil terakhir sebagai contoh
            ax4.plot(sample_result['t_data'], sample_result['rps_data'], 'b-', label='RPS Measured')
            ax4.set_xlabel('Time (s)')
            ax4.set_ylabel('RPS')
            ax4.set_title(f'Sample RPS Response - {sample_result["duty_cycle"]}% {sample_result["direction"]}')
            ax4.legend()
            ax4.grid(True)
        
        plt.tight_layout()
        
        # Simpan plot dengan timestamp untuk menghindari konflik
        import datetime
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        plot_filename = f'motor_characterization_plots_{timestamp}.png'
        
        try:
            plt.savefig(plot_filename, dpi=300, bbox_inches='tight')
            print(f"Plot karakterisasi disimpan sebagai '{plot_filename}'")
        except PermissionError:
            print("Tidak dapat menyimpan plot (permission denied)")
        
        plt.show()
    
    def close(self):
        """
        Tutup koneksi LabJack
        """
        self.lj.set_dutycycle(value1=0)
        self.lj.close()
        del self.lj

# Fungsi utama untuk menjalankan karakterisasi
def main():
    print("=== PROGRAM KARAKTERISASI MOTOR DC ===")
    print("Program ini akan menentukan nilai Km dan Tm motor secara otomatis")
    
    try:
        # Inisialisasi karakterisasi motor
        motor_char = MotorCharacterization()
        
        # Pilihan mode pengujian
        print("\nPilih mode pengujian:")
        print("1. Karakterisasi lengkap (semua duty cycle)")
        print("2. Test single duty cycle")
        
        choice = input("Masukkan pilihan (1/2): ").strip()
        
        if choice == '1':
            motor_char.run_full_characterization()
        
        elif choice == '2':
            duty_cycle = float(input("Masukkan duty cycle (%): "))
            direction = input("Masukkan arah (CW/CCW): ").strip().upper()
            
            if direction not in ['CW', 'CCW']:
                direction = 'CW'
                print("Arah tidak valid, menggunakan CW")
            
            motor_char.test_single_duty_cycle(duty_cycle, direction)
            motor_char.save_results()
        
        else:
            print("Pilihan tidak valid")
            return
        
        print("\n=== KARAKTERISASI SELESAI ===")
        
    except Exception as e:
        print(f"Error during characterization: {e}")
    
    finally:
        try:
            motor_char.close()
        except:
            pass

if __name__ == "__main__":
    main()