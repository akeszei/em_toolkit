#!/usr/bin/env python3

## Author: Alexander Keszei
## 2022-05-09: Version 1 adapted from mrc_viewer.py to take in large raw tomo stack files 
## 2026-11-23: Adapted to make tilt_picker.py, focused on picking contours through the tilt series that can be passed back to IMOD

"""
To Do:
    - Clean up unused functions
    - Re-implement save_jpg function and Ctrl + s hotkey
    - Are top functions best packed into MrcData object?
    - Make Ctrl + S save the picked coordinates to load again later (allow for more than one feature per img?)
    - Center-of-mass snapping on pick?? Might be interesting to have a function try to center the pick? Can add a toggle to enable/disable
""" 

#region Imports

import tkinter as tk
from tkinter import colorchooser
from tkinter.filedialog import askopenfilename
from tkinter.filedialog import asksaveasfilename
from tkinter.messagebox import showerror
from tkinter import ttk
import numpy as np
import os, sys, copy, colorsys
from multiprocessing import Process, Pool
import time
try:
    from PIL import Image as PIL_Image
    from PIL import ImageTk
except:
    print("Problem importing PIL, try installing Pillow via:")
    print("   $ pip install --upgrade Pillow")

import mrcfile
import starfile
import pandas as pd
try:
    import cv2 ## for resizing images with a scaling factor
except:
    print("Could not import cv2, try installing OpenCV via:")
    print("   $ pip install opencv-python")

#endregion 


#region Utils

def usage():
    print("================================================================================================")
    print(" Open an IMOD-generated tiltseries and optionally a countour data. Use this program to  ")
    print(" more easily flip through tiltseries and correct/make new contours to re-run alignment: ")
    print("    $ tilt_picker.py  <input>.mrc")
    print("------------------------------------------------------------------------------------------------")
    print(" Can set options on loadup to bypass defaults: ")
    print("           --scale (0.25) : rescale displayed frame images by a value in range (0,inf)")
    print("          --lowpass (10) : set lowpass filter")
    print("             --sigma (3) : set sigma filter contrast ")
    print("             --i : text file with contour data to load, e.g. from: $ model2point -c tomo.fid contours.txt")
    print("                                           contour_#   x_pixel   y_pixel   z_pixel")

    print("------------------------------------------------------------------------------------------------")
    print(" Keyboard shortcuts: ")
    # print("    Ctrl + e : Save out a '..._extracted.mrcs' file with picked coordinates across the stack")
    print("    Ctrl + q : Quit program")
    print("================================================================================================")
    return 

def parse_cmdline(cmds):
    ## check for help flag 
    for cmd in cmds:
        if cmd in ['-h', '--h', '--help', '-help']:
            print(" Help flag called: %s" % cmd)
            usage()
            sys.exit()

    ## set up return variable defaults  
    scale = 0.25
    lowpass = 10 
    sigma = 3
    input_file = None
    input_contour_file = None

    ## parse through the commandline entries for specific flags 
    for i in range(len(cmds)):
        cmd = cmds[i]

        ## check for input .MRCS or .MRC file 
        if cmd[-5:].lower() == '.mrcs' or cmd[-4:].lower() == '.mrc':
            print(" Input file detected: %s" % cmd)
            input_file = cmd

        if cmd == '--scale':
            scale = cast_flag_input_to_type(cmds, i, float(), DEFAULT=scale)

        if cmd == '--lowpass':
            lowpass = cast_flag_input_to_type(cmds, i, int(), DEFAULT=lowpass)

        if cmd == '--sigma':
            sigma = cast_flag_input_to_type(cmds, i, float(), DEFAULT=sigma)

        if cmd == '--threads' or cmd == '--j':
            threads = cast_flag_input_to_type(cmds, i, int(), DEFAULT=threads)

        if cmd == '--i':
            input_contour_file = cast_flag_input_to_type(cmds, i, str())


    ## sanity check necessary inputs are populated 
    if input_file == None:
        print(" No input .MRC/.MRCS file was given!")
        usage()
        sys.exit()

    return scale, lowpass, sigma, input_file, threads, input_contour_file

def cast_flag_input_to_type(cmdline, flag_index, dtype, DEFAULT = None):
    """
    PARAMETERS 
        cmdline = the list of commands given by sys.argv
        flag_index = the index of the flag in question 
        dtype = an example of the type we wish to cast to (e.g. float(), 0.25, bool, ...)
        DEFAULT = optional parameter to pass in a default value, so failure mode will return this default 
    RETURNS 
        user_input_as_type = the input casted to the given dtype
        ... otherwise will crash with useful output to the user 
    """
    ## set up the return variable 
    user_input_as_type = None 
    ## ensure there is an input given for the flag at the subsequent index 
    if len(cmdline) > flag_index + 1:
        ## if there is room for an input, try casting it to the correct type by checking the dtype given 

        ## Float type
        if isinstance(dtype, float):
            try:
                user_input_as_type = float(cmdline[flag_index + 1])
                print(" %s flag detected: %s" % (cmdline[flag_index], cmdline[flag_index + 1]))
            except:
                print(" %s flag was given an unexpected input: %s" % (cmdline[flag_index], cmdline[flag_index + 1]))
                if not DEFAULT is None:
                    return DEFAULT
                else:
                    sys.exit()

        ## Int type
        if isinstance(dtype, int):
            try:
                user_input_as_type = int(cmdline[flag_index + 1])
                print(" %s flag detected: %s" % (cmdline[flag_index], cmdline[flag_index + 1]))
            except:
                print(" %s flag was given an unexpected input: %s" % (cmdline[flag_index], cmdline[flag_index + 1]))
                if not DEFAULT is None:
                    return DEFAULT
                else:
                    sys.exit()

        ## String type
        if isinstance(dtype, str):
            try:
                user_input_as_type = str(cmdline[flag_index + 1])
                print(" %s flag detected: %s" % (cmdline[flag_index], cmdline[flag_index + 1]))
            except:
                print(" %s flag was given an unexpected input: %s" % (cmdline[flag_index], cmdline[flag_index + 1]))
                sys.exit()

        ## Bool type
        if isinstance(dtype, bool):
            try:
                user_input_as_type = bool(cmdline[flag_index + 1])
                print(" %s flag detected: %s" % (cmdline[flag_index], cmdline[flag_index + 1]))
            except:
                print(" %s flag was given an unexpected input: %s" % (cmdline[flag_index], cmdline[flag_index + 1]))
                sys.exit()
    else:
        print(" %s flag was given with no input!" % cmdline[flag_index])
        sys.exit()

    return user_input_as_type

def sigma_contrast(im_array, sigma, DEBUG = False):
    """ Rescale the image intensity levels to a range defined by a sigma value (the # of
        standard deviations to keep). Can perform better than auto_contrast when there is
        a lot of dark pixels throwing off the level balancing.
    """
    stdev = np.std(im_array)
    mean = np.mean(im_array)
    minval = mean - (stdev * sigma)
    maxval = mean + (stdev * sigma)

    if minval < 0: 
        minval = 0
    if maxval > 255:
        maxval = 255

    if DEBUG:
        print("  >> Apply sigma_contrast: %s" % sigma)

    ## remove pixels above/below the defined limits
    im_array = np.clip(im_array, minval, maxval)
    ## rescale the image into the range 0 - 255
    im_array = ((im_array - minval) / (maxval - minval)) * 255

    return im_array.astype('uint8')

def lowpass(img, threshold, pixel_size, DEBUG = False):
    """ An example of a fast implementation of a lowpass filter (not used here)
        ref: https://wsthub.medium.com/python-computer-vision-tutorials-image-fourier-transform-part-3-e65d10be4492
    """

    ## create circle mask at a resolution given by the threshold and pixel size
    radius = int(img.shape[0] * pixel_size / threshold)
    if DEBUG: print("  >> Lowpass image: %s Ang " % (threshold))
    mask = np.zeros_like(img)
    cy = mask.shape[0] // 2
    cx = mask.shape[1] // 2
    cv2.circle(mask, (cx,cy), radius, (255,255), -1)[0]
    ## blur the mask
    lowpass_mask = cv2.GaussianBlur(mask, (19,19), 0)

    f = cv2.dft(img.astype(np.float32), flags=cv2.DFT_COMPLEX_OUTPUT)
    f_shifted = np.fft.fftshift(f)
    f_complex = f_shifted[:,:,0]*1j + f_shifted[:,:,1]
    f_filtered = lowpass_mask * f_complex
    f_filtered_shifted = np.fft.fftshift(f_filtered)
    inv_img = np.fft.ifft2(f_filtered_shifted) # inverse F.T.
    filtered_img = np.abs(inv_img)
    filtered_img -= filtered_img.min()
    filtered_img = filtered_img*255 / filtered_img.max()
    filtered_img = filtered_img.astype(np.uint8)

    ## to view the fft we need to play with the results
    f_abs = np.abs(f_complex)
    f_bounded = 20 * np.log(f_abs) # we take the logarithm of the absolute value of f_complex, because f_abs has tremendously wide range.
    f_img = 255 * f_bounded / np.max(f_bounded) ## convert data to grayscale based on the new range
    f_img = f_img.astype(np.uint8)
    return filtered_img, f_img

def get_fixed_array_index(current_object_number, maximum_number_of_columns):
    """ For a given fixed array width (column max) and object number, return its corresponding array index
    """
    row = int(current_object_number / maximum_number_of_columns)
    col = current_object_number % maximum_number_of_columns
    # print(" get_fixed_array_index -> (%s, %s)" % (row, col))
    return row, col

def get_PhotoImage_obj(img_nparray):
    """ Convert an input numpy array grayscale image and return an ImageTk.PhotoImage object
    """
    PIL_img = PIL_Image.fromarray(img_nparray.astype(np.uint8))  #.convert('L')

    img_obj = ImageTk.PhotoImage(PIL_img)
    return img_obj

def get_mrc_raw_data(file, DEBUG = True):
    """ file = .mrc file
        returns np.ndarray of the mrc data using mrcfile module
    """
    ## NOTE atm works for mrc mode 2 but not mode 6
    with mrcfile.open(file) as mrc:
        image_data = mrc.data.astype(np.float32) ## need to cast it as a float32, since some mrc formats are uint16! (i.e. mode 6)

        # pixel_size = np.around(mrc.voxel_size.item(0)[0], decimals = 2)
        pixel_size = np.around(mrc.voxel_size['x'], decimals = 2)

        ## deal with single frame mrcs files as special case
        if len(mrc.data.shape) == 2:
            y_dim, x_dim = mrc.data.shape[0], mrc.data.shape[1]
            z_dim = 1
        else:
            ## X axis is always the last in shape (see: https://mrcfile.readthedocs.io/en/latest/usage_guide.html)
            y_dim, x_dim, z_dim = mrc.data.shape[1], mrc.data.shape[2], mrc.data.shape[0]

        # ## Read the dtype of the image array 
        # dtype = mrc.data.dtype

    ## set defaults 
    if pixel_size == 0:
        print(" ... pixel size of 0 read from header, setting manually 1")        
        pixel_size = 1.0

    if DEBUG:
        print("   >> image dimensions (x, y, z) = (%s, %s, %s)" % (x_dim, y_dim, z_dim))
        print("   >> pixel size = %s Ang/px" % pixel_size)

    return image_data, pixel_size, x_dim, y_dim, z_dim

def mrc2grayscale(mrc_raw_data, pixel_size, lowpass_threshold):
    """ Convert raw mrc data into a grayscale numpy array suitable for display
    """
    # print(" min, max = %s, %s" % (np.min(mrc_raw_data), np.max(mrc_raw_data)))
    ## remap the mrc data to grayscale range
    remapped = (255*(mrc_raw_data - np.min(mrc_raw_data))/np.ptp(mrc_raw_data)).astype(np.uint8) ## remap data from 0 -- 255 as integers

    # lowpassed, ctf = lowpass(remapped, lowpass_threshold, pixel_size) # ~0.8 sec
    lowpassed, ctf = lowpass(remapped, lowpass_threshold, pixel_size) # ~0.7 sec

    return lowpassed, ctf

def coord2freq(x, y, fft_width, fft_height, angpix, DEBUG = False):
    """ For a given coordinate in an FFT image, return the frequency spacing corresponding to that position (i.e. resolution ring)
    PARAMETERS
        x = int(), x-axis pixel position in centered FFT
        y = int(), y-axis pixel position in centered FFT
        fft_width = int(), magnitude (in pixels) of x-axis
        fft_height = int(), magnitude (in pixels) of y-axis
        angpix = float(), resolution corresponding to real space image
    RETURNS
        frequency = float(), resolution (in Angstroms) corresponding to that pixel position
        difference_vector_magnitude = float(), the length of the ring corresponding to that frequency spacing (mainly needed for drawing)
    """
    ## calculate the angular distance of the picked coordinate from the center of the image
    FFT_image_center_coordinate = ( int(fft_width / 2), int(fft_height / 2))
    difference_vector = tuple(b - a for a, b in zip( (x, y), FFT_image_center_coordinate))
    difference_vector_magnitude = np.linalg.norm(difference_vector)
    ## convert the magnitude value into frequency value in units angstroms
    frequency = ( 1 / ( difference_vector_magnitude / fft_width ) ) * angpix

    if DEBUG:
        print(" ==============================================================================")
        print(" coord2freq :: inputs:")
        print("   pixel position = (%s, %s)" % (x, y))
        print("   im dimensions = (%s, %s)" % (fft_width, fft_height))
        print("   im angpix = %.2f" % angpix)
        print("  >> FFT image center coordinate = (%s, %s)" % FFT_image_center_coordinate)
        print(" >> Vector magnitude in pixels = ", difference_vector_magnitude)
        print(" >> Frequency of radial pixel position = " + "{:.2f}".format(frequency) + " Ang")
        print(" ==============================================================================")
    return frequency, difference_vector_magnitude

def resize_image(img_nparray, scaling_factor, DEBUG = False):
    """ Uses OpenCV to resize an input grayscale image (0-255, 2d array) based on a given scaling factor
            scaling_factor = float()
    """
    # original_width = img_nparray.shape[1]
    # original_height = img_nparray.shape[0]
    scaled_width = int(img_nparray.shape[1] * scaling_factor)
    scaled_height = int(img_nparray.shape[0] * scaling_factor)
    if DEBUG: print("  >> Resize image: (%s, %s) -> (%s, %s)" % (img_nparray.shape[0], img_nparray.shape[1], scaled_width, scaled_height))
    resized_im = cv2.resize(img_nparray, (scaled_width, scaled_height), interpolation=cv2.INTER_AREA) 
    # resized_im = cv2.resize(img_nparray, (scaled_width, scaled_height)) ## note: default interpolation is INTER_LINEAR, and does not work well for noisy EM micrographs 

    return resized_im

def check_if_two_ranges_intersect(x0, x1, y0, y1, DEBUG = False):
    """ For two well-ordered ranges (x0 < x1; y0 < y1), check if there is any intersection between them.
        See: https://stackoverflow.com/questions/3269434/whats-the-most-efficient-way-to-test-two-integer-ranges-for-overlap/25369187
        An efficient way to quickly calculate if the erase brush hits a marked coordinate in the image.
    """
    ## sanity check input
    if (x0 > x1):
        print("ERROR: Incorrect range provided, x0 -> x1 == %s -> %s" % (x0, x1))

    if y0 > y1:
        print("ERROR: Incorrect range provided, y0 -> y1 == %s -> %s" % (y0, y1))

    if x0 <= y1 and y0 <= x1:
        if DEBUG:  
            print(" compare intersection of ranges: [a, b] & [c, d] == [%s, %s] & [%s, %s] :: TRUE" % (x0, x1, y0, y1))
        return True
    else:
        if DEBUG:  
            print(" compare intersection of ranges: [a, b] & [c, d] == [%s, %s] & [%s, %s] :: FALSE" % (x0, x1, y0, y1))
        return False

def process_single_image(input_array, scale_factor, pixel_size, lowpass_threshold, sigma):
    """
    PARAMETERS
        im_array = raw data of image as an nparray 
    RETURNS
        im_obj = PhotoImage object useable for display on Tk 
    """
    ## it is much faster if we scale down the image prior to doing filtering
    img_scaled = resize_image(input_array, scale_factor)

    grayscale_img_array, ctf_arr = mrc2grayscale(img_scaled, pixel_size / scale_factor, lowpass_threshold)

    img_contrasted = sigma_contrast(grayscale_img_array, sigma)

    return img_contrasted

def parse_contour_file(fname, VERBOSE = True):
    """
    Take in contour data text file in the form: 'contour_#  x  y  z', e.g.
        0  23  41  0
        0  25  50  1 
        ...
    And return a dictionary of the structure: 'contour_#' : [ (x,y,z), ... ]
    """

    d = dict()

    if not os.path.isfile(fname):
        ## return a null container 
        print(" Input file does not exist: ", fname)
        return d

    ## define the expected column positions for specific headers 
    COLUMN_contour_index = 0
    COLUMN_x_pixel = 1
    COLUMN_y_pixel = 2
    COLUMN_z_pixel = 3

    
    with open(fname, "r", encoding="utf-8") as f:
        counter = 0
        for l in f:
            line = l.strip()
            col_data = line.split()

            current_contour_index = int(col_data[COLUMN_contour_index])
            current_x = int(float(col_data[COLUMN_x_pixel]))
            current_y = int(float(col_data[COLUMN_y_pixel]))
            current_z = int(float(col_data[COLUMN_z_pixel]))

            if len(col_data) != 4:
                print(" Input contour file (%s) does not contain the expected number of columns, e.g. must be of the structure:")
                print("              contour_#   x_px  y_px  z_px")
                continue 
            else:
                hex_code_color = get_unique_hexcode(current_contour_index, 30)

                try:
                    ## check if there already exists a list of coordinates for this given slice 
                    if str(current_contour_index) in d:
                        d[str(current_contour_index)][0].append((current_x, current_y, current_z))
                        counter += 1
                    else:
                        d[str(current_contour_index)] = [ [(current_x, current_y, current_z)], hex_code_color]
                        counter += 1
                except:
                    print(" Could not parse column value from contour file")

    if VERBOSE:
        print(" Read %s contours, containing %s points" % (len(d), counter))
        i = 0
        for c in d:
            print("     Contour #%s :: %s points, %s hex color" % (c, len(d[c][0]), d[c][1]))
            i+=1
            if i > 2:
                print(" ...")
                break 


    return d

def get_unique_hexcode(i, i_max):
    """
        i = current index
    i_max = total expected number of colors we anticipate
    """

    ## set color based on contour value 
    hue = i / i_max
    r, g, b = colorsys.hsv_to_rgb(hue, 0.75, 0.90)
    ## Convert 0.0-1.0 floats to a standard Hex code
    hex_color = f"#{int(r*255):02x}{int(g*255):02x}{int(b*255):02x}"

    ## use a while loop here to continue increasing i until we geta unique color?
    # if hex_color in avoid:
    #     i = i + 1 

    return hex_color

def distance_score(x1,y1,x2,y2):
    score = abs(x2 - x1) + abs(y2 - y1)

    return score

def convert_to_linux_newlines(file_path: str) -> None:
    """
    Generated by Gemini.
    Opens a text file, reads it into memory, and overwrites it 
    ensuring it uses strict Linux (LF) line endings.
    """
    # 1. Read the file into memory 
    # (Python's universal newline mode converts \r\n to \n automatically)
    with open(file_path, 'r', encoding='utf-8') as f:
        content = f.read()
    
    # 2. Write the data back out with strict Linux line endings
    with open(file_path, 'w', newline='\n', encoding='utf-8') as f:
        f.write(content)

    return 


#endregion 


#region Class MrcData
class MrcData():
    """
    A class object for loading an .MRC/.MRCS image and handling its accompanying data (e.g. processed images, associated coordinates, ...). Initialize this object with the file and desired default parameters:
        mrcdata = MrcData(image_name, scale_factor, lowpass_threshold, sigma_contrast)
    """

    def __init__(self, fname, input_scale = 0.25, input_lowpass = 10, input_sigma = 3, threads = 4, input_contour_file = None):
        print("=========================================")
        print("      MrcData class initialized")
        print("-----------------------------------------")
        print(" Unpacking MRC data from: %s" % fname)

        self.threads = threads
        if self.threads > 1:
            self.PARALLEL_PROCESSING = True
        else: 
            self.PARALLEL_PROCESSING = False
        self.scale_factor = input_scale
        self.lowpass_threshold = input_lowpass
        self.sigma_contrast = input_sigma
        self.raw_data, self.pixel_size, self.x, self.y, self.z = get_mrc_raw_data(fname)
        self.fname = fname
        self.coordinates_raw = {} ## expected structure: { str(slice_index) : [ (x1, y1), ... (x, y) ], ... }, coordinates are in original pixel dimensions 
        self.process_raw_data()
    
        self.contour_data = dict() ## expected structure is a string for the contour number, then a list containing a list of coordinates for each contour point and the color hexcode for that given contour: { 'contour_#' : [ [(x,y,z), ...], 'hex_code' ] }

        if input_contour_file is not None:
            print(" Loading contour data from file: ", input_contour_file)
            self.contour_data = parse_contour_file(input_contour_file)


        return

    def add_coordinate(self, slice_index, x, y, box_width, SCALE_FACTOR = -1):
        """
        PARAMETERS 
            slice_index = which z stack these coordinates belong to
            x, y = pixel position of the coordinate in the scaled image 
            box_width = size of the box (in Angstroms) for a particle to check for clashes
            SCALE_FACTOR = default is negative, which reads scale factor from self.scale_factor, add in specific value to use a custom scaling factor when running this function
        """
        if SCALE_FACTOR < 0:
            ## interpolate the picked coordinates back to the raw image coordinates 
            x = int(x / self.scale_factor) 
            y = int(y / self.scale_factor)
        else:
            x = int(x / SCALE_FACTOR)
            y = int(y / SCALE_FACTOR)
        box_width_px = int(box_width / self.pixel_size)

        ## check if there already exists a list of coordinates for this given slice 
        if str(slice_index) in self.coordinates_raw:

            ## negative box values mean to avoid checking clashes
            if box_width > 0:

                ## check if the pick is a clash with any coordinates
                if self.is_clashing(x, y, box_width_px, self.coordinates_raw[str(slice_index)], slice_index):
                    print(" New coordinate clashes with existing coordinate")
                    pass
                else:
                    self.coordinates_raw[str(slice_index)].append((x, y))
                    print(" Adding coordinate to slice: %s -> (%s, %s)" % (slice_index, x, y))
            else:
                self.coordinates_raw[str(slice_index)].append((x, y))    

        else:
            self.coordinates_raw[str(slice_index)] = [(x, y)]
            print(" Adding coordinate to slice: %s -> (%s, %s)" % (slice_index, x, y))
        return 

    def add_contour_point(self, contour_index, x, y, z, SCALE_FACTOR = -1):
        if SCALE_FACTOR < 0:
            ## interpolate the picked coordinates back to the raw image coordinates 
            x = int(x / self.scale_factor) 
            y = int(y / self.scale_factor)
        else:
            x = int(x / SCALE_FACTOR)
            y = int(y / SCALE_FACTOR)

        print(" Add point to contour: ")
        print("    contour idx = ", contour_index)
        print("          point = (%s, %s, %s)" % (x, y, z))

        if str(contour_index) in self.contour_data:
            ## add or update the point for this contour at the given z slice 
            current_contour_data = self.contour_data[str(contour_index)]
            ## remove any points that have the same z value  
            remove_points_from_z = [p for p in current_contour_data[0] if p[2] != z]
            ## add the new point to the contour list 
            remove_points_from_z.append((x,y,z))
            ## update the contour data on the object 
            self.contour_data[str(contour_index)][0] = remove_points_from_z

        return 

    def remove_contour_point(self, contour_index, z):

        print(" Remove any points for contour #%s on slice %s" % (contour_index, z))

        if str(contour_index) in self.contour_data:
            ## add or update the point for this contour at the given z slice 
            current_contour_data = self.contour_data[str(contour_index)]
            ## remove any points that have the same z value  
            remove_points_from_z = [p for p in current_contour_data[0] if p[2] != z]
            ## update the contour data on the object 
            self.contour_data[str(contour_index)][0] = remove_points_from_z

        return 

    def create_contour(self, VERBOSE = True):
        ## find the indexes that exist 
        if len(self.contour_data) > 0:
            ## get the indices
            idxs = [] 
            for i in self.contour_data:
                idxs.append(int(i))
            
            ## increment from the largest existing number 
            idxs.sort()
            new_value = idxs[-1] + 1

            ## prepare the new contour data structure: [ [], hex_code ]
            hex_code_color = get_unique_hexcode(new_value, 30)
            self.contour_data[str(new_value)] = [ [], hex_code_color]

        else:
            new_value = 1

            ## prepare the new contour data structure: [ [], hex_code ]
            hex_code_color = get_unique_hexcode(new_value, 30)
            self.contour_data[str(new_value)] = [ [], hex_code_color]

        if VERBOSE: print(" New contour created: #%s" % new_value)
        ## set the new contour as the active one by returning the new value for the MainUI to read and set 
        return new_value

    def delete_contour(self, i, VERBOSE = True):
        if not str(i) in self.contour_data:
            print(" WARNING : Tried to delete contour (#%s) that doesnt exist!" % i)
            return 0

        nearby_contour = i - 1
        if nearby_contour == 0:
            nearby_contour = 1

        ## delete it
        del self.contour_data[str(i)]

        ## re-assign contour indices to fill up the empty space left after deletion 
        d = dict()
        counter = 1
        for k in self.contour_data:
            d[str(counter)] = self.contour_data[k]
            counter += 1

        self.contour_data = d

        if VERBOSE: print(" Deleted contour #%s" % i)
        return nearby_contour

    def get_nearest_contour(self, input_x, input_y, input_z):
        print(" Get nearest contour to point: (%s, %s, %s)" % (input_x,input_y,input_z))

        contour = 1

        ## find all the points on the the current slice 
        points_on_z_slice = []
        for c_str in self.contour_data:
            for p in self.contour_data[c_str][0]:
                x, y, z = p[0], p[1], p[2]
                if z == input_z:
                    ## calculate the neighbour score
                    nearness = distance_score(x, y, input_x, input_y)
                    points_on_z_slice.append( (int(c_str), nearness) )

        if len(points_on_z_slice) > 0:
            ## sort list of points by the nearness score and get the first entry, which has the lowest score (and is cloest)
            points_on_z_slice.sort(key=lambda x: x[1])
            return points_on_z_slice[0][0]


        return contour

    def is_clashing(self, input_x, input_y, box_width, coordinates, slice_index, DEBUG = False):
        """
        PARAMETERS
            input_x, input_y = coordinates of the new coordinate in raw pixel values 
            box_width = pixel width of the box being used for extraction 
            coordinates = list of existing coordinate for this given slice 
            slice_index = the index of the current slice we are editing/checking
        """
        ## Calculate the boundaries to use for the clash check
        box_halfwidth = int(box_width / 2)
        # print(" box width in pixels = %s" % box_width)

        for (x, y) in coordinates:
            if DEBUG:
                print(" CLASH TEST :: mouse_position = ", input_x, input_y, " ; existing coord = " , x, y)
            ## check x-position is in range for potential clash
            if x - box_halfwidth <= input_x <= x + box_halfwidth:
                ## check y-position is in range for potential clash
                if y - box_halfwidth <= input_y <= y + box_halfwidth:
                    ## if both x and y-positions are in range, we have a clash
                    self.coordinates_raw[str(slice_index)].remove((x, y)) # remove the coordinate that clashed
                    return True # for speed, do not check further coordinates (may have to click multiple times for severe overlaps)
        return False

    def remove_coordinate(self, slice_index, x, y, DEBUG = False):
        if DEBUG: print(" Remove coordinate: (%s, %s, %s)" % (x, y, slice_index))
        self.coordinates_raw[str(slice_index)].remove((x, y))
        return 
    
    def clear_coordinates_from_slice(self, slice_index):
        print(" Clear coordinates from slice: %s" % slice_index)
        if str(slice_index) in self.coordinates_raw:
            del self.coordinates_raw[str(slice_index)]
        else:
            print(" Warning :: no coordinates were detected for this slice to clear! Ignoring request.")
        return 

    def remove_clashes_above_below(self, z, clash_z_distance_Ang, clash_xy_distance_Ang, DEBUG = True):
        ## determine the number of slices above & below we need to collate particle coordinates from 
        z_clash_half_distance_px = int((clash_z_distance_Ang / self.pixel_size)/2)
        xy_clash_half_distance_px = int((clash_xy_distance_Ang / self.pixel_size) / 2)

        if DEBUG: print(" REMOVE clashes from planes above/below slice %s (clash distance = %s Ang, %s slices above/below)" % (z, clash_z_distance_Ang, z_clash_half_distance_px))

        ## collate the coordinate data for each slice above & below by this half distance
        coordinates_above_below = []
        for i in range(z_clash_half_distance_px + 1):
            if i == 0:
                continue 
            positive_slice = z + i
            if str(positive_slice) in self.coordinates_raw:
                for coordinate in self.coordinates_raw[str(positive_slice)]:
                    coordinates_above_below.append(coordinate)
            negative_slice = z + (i*-1)
            if str(negative_slice) in self.coordinates_raw:
                for coordinate in self.coordinates_raw[str(negative_slice)]:
                    coordinates_above_below.append(coordinate)
        if DEBUG: print(" ... %s coordinates were found within the clash distance above " % len(coordinates_above_below))

        ## iterate over the current coordinate list and remove clashes from the identified coordinates in the above/below planes 
        erase_coordinates = [] # avoid changing dictionary until after iteration complete
        ## find all coordinates that clash
        if str(z) in self.coordinates_raw:
            if len(self.coordinates_raw[str(z)]) > 0:
                for coord in self.coordinates_raw[str(z)]:
                    ## set up a flag to capture when this coordinate is found to be clashing early 
                    CLASH_DETECTED = False
                    ## get each coordinate on the current slice we are evaluating  
                    current_x = coord[0]
                    current_y = coord[1]
                    ## for each coordinate on the current slice, check if it clashes with any points in the planes above/below
                    for coord_above_below in coordinates_above_below:
                        ## on the first clash we find, avoid further calculation by setting this flag to True and existing this nested for loop 
                        if CLASH_DETECTED: break 
                        ## for the point above/below, establish its clash limits 
                        x_max = int(coord_above_below[0] + xy_clash_half_distance_px)
                        x_min = int(coord_above_below[0] - xy_clash_half_distance_px)
                        y_max = int(coord_above_below[1] + xy_clash_half_distance_px)
                        y_min = int(coord_above_below[1] - xy_clash_half_distance_px)

                        if check_if_two_ranges_intersect(current_x - xy_clash_half_distance_px, current_x + xy_clash_half_distance_px, x_min, x_max, DEBUG = False): # x0, x1, y0, y1
                            if check_if_two_ranges_intersect(current_y - xy_clash_half_distance_px, current_y + xy_clash_half_distance_px, y_min, y_max, DEBUG = False): # x0, x1, y0, y1
                                erase_coordinates.append(coord)
                                CLASH_DETECTED = True
                                ## if the coordinate is added, we can move to the next coordinate immediately 
                    ## if we reach here we can continue early to the next coordinate  
                    if CLASH_DETECTED: continue 

        for (x, y) in erase_coordinates:
            self.remove_coordinate(z, x, y)

        return 

    def process_raw_data(self):
        ## reset the processed data variable 
        self.processed_data = list()
        start_time = time.time() ## for images >500px, there is a speed up when using 8 threads on my laptop (~4.7s versus ~10.1s), for smaller images it may actually be faster to avoid the overhead needed to set up parallel processing!


        if self.PARALLEL_PROCESSING:
            print(" Parallel processing :: %s threads" % self.threads)
            ## multithreading set up
            tasks = []
            for z_slice in range(self.z):
                ## find the raw mrc data for the corresponding slice 
                slice_array = self.raw_data[z_slice,:,:]
                ## load each slice to be processed into the working batch 
                tasks.append(slice_array) 

            ### use Pool to split the working batch across threads with a target function  
            try:
                ## define total workset inputs
                dataset = []
                for task in tasks:
                    dataset.append((task, self.scale_factor, self.pixel_size, self.lowpass_threshold, self.sigma_contrast))
                
                ## prepare pool of workers
                pool = Pool(self.threads)
                ## assign workload to pool
                results = pool.starmap(process_single_image, dataset)
                ## close the pool from recieving any other tasks
                pool.close()
                ## merge with the main thread, stopping any further processing until workers are complete
                pool.join()

            except KeyboardInterrupt:
                print("Multiprocessing run killed")
                pool.terminate()

            for result in results:
                ## cast each processed image as a PhotoImage obj
                im_obj = get_PhotoImage_obj(result)

                self.processed_data.append(im_obj)
                print(" # z-slices processed = ", len(self.processed_data), end="\r", flush=True)

        else:
            for z_slice in range(self.z):
                print(" # z-slices processed = ", z_slice + 1, end="\r", flush=True)
                
                ## find the raw mrc data for the corresponding slice 
                slice_array = self.raw_data[z_slice,:,:]

                im_arr = process_single_image(slice_array, self.scale_factor, self.pixel_size, self.lowpass_threshold, self.sigma_contrast)

                im_obj = get_PhotoImage_obj(im_arr)

                self.processed_data.append(im_obj)

        print()
        end_time = time.time()
        total_time_taken = end_time - start_time
        print("... runtime = %.2f sec" % total_time_taken)

        return  
    
    def get_processed_slice_unscaled_as_array(self, z_slice, DEBUG = True):
        """
        For template generation and picking, use an uncompressed image for all work 
        """
        ## find the raw mrc data for the corresponding slice 
        slice_array = self.raw_data[z_slice,:,:]
        ## it is much faster if we scale down the image prior to doing filtering
        grayscale_img_array = mrc2grayscale(slice_array, self.pixel_size, self.lowpass_threshold)
        img_contrasted = sigma_contrast(grayscale_img_array, self.sigma_contrast)  
        # im_obj = get_PhotoImage_obj(img_contrasted)
        if DEBUG: print("  get_processed_slice_unscaled_as_array -> ", type(img_contrasted), img_contrasted.shape)
        return img_contrasted 

    def resize_images(self, new_scale_factor):
        print(" Rescale processed images: %s" % new_scale_factor)
        if new_scale_factor == self.scale_factor:
            print(" ... new scale factor is same as current factor. Make no changes")
        else:
            self.scale_factor = new_scale_factor
            self.process_raw_data()
        return 
    
    def set_lowpass_threshold(self, new_lowpass_threshold):
        if new_lowpass_threshold == self.lowpass_threshold:
            print(" ... new lowpass threshold is same as current threshold. Make no changes")
        else:
            self.lowpass_threshold = new_lowpass_threshold
            self.process_raw_data()
        return 
    
    def set_sigma_contrast(self, new_sigma_contrast):
        if new_sigma_contrast == self.sigma_contrast:
            print(" ... new sigma contrast is same a current sigma contrast. Make no changes")
        else:
            self.sigma_contrast = new_sigma_contrast
            self.process_raw_data()
        return 

    def extract_particles(self, box_width):
        """
        PARAMETERS 
            box_width = size of the box to extract, in Angstroms 
        """
        extracted_imgs = []
        ## Calculate the box dimensions in pixels 
        box_halfwidth_px = int((box_width / self.pixel_size)/2)
        ## Determine the dtype of the original dat 
        dtype = self.raw_data.dtype

        print(" Extract particles (%s Ang / %s px box size): " % (box_width, 2 * box_halfwidth_px))
        for z in self.coordinates_raw:
            print(" ... slice %s" % z)
            im_array = self.raw_data[int(z),:,:]
            for coord in self.coordinates_raw[z]:
                print("         (%s, %s)" % coord)
                x0 = coord[0] - box_halfwidth_px
                y0 = coord[1] - box_halfwidth_px
                x1 = coord[0] + box_halfwidth_px
                y1 = coord[1] + box_halfwidth_px

                extracted_img = im_array[y0:y1,x0:x1]
                extracted_imgs.append(extracted_img)

        ## prepare a reasonable output name adjusting for both expected extensions
        if self.fname[-5:].lower() == '.mrcs':
            output_mrcs_name =  self.fname[:-5] + "_extracted.mrcs"
        elif self.fname[-4:].lower() == '.mrc':
            output_mrcs_name = self.fname[:-4] + "_extracted.mrcs"

        if len(extracted_imgs) > 0:
            self.make_empty_mrcs(len(extracted_imgs), (x1 - x0, y1 - y0), dtype, output_mrcs_name)
            self.write_frames_to_empty_mrcs(output_mrcs_name, extracted_imgs)

            print("======================================")
            print(" Written %s frames to: %s" % (len(extracted_imgs), output_mrcs_name))
            print("--------------------------------------")
        else:
            print("======================================")
            print(" No frames were selected! No subset.mrcs file will be created...")
            print("--------------------------------------")

        return
    
    def make_empty_mrcs(self, stack_size, mrc_dimensions, dtype, fname, DEBUG = True):
        """ Prepare an empty .MRCS in memory of the correct dimensionality
        """
        with mrcfile.new(fname, overwrite=True) as mrcs:
            mrcs.set_data(np.zeros(( stack_size, ## stack size
                                    mrc_dimensions[1], ## pixel height, 'Y'
                                    mrc_dimensions[0]  ## pixel length, 'X'
                                    ), dtype=np.dtype(getattr(np, str(dtype)))
                                ))

            ## set the mrcfile with the correct header values to indicate it is an image stack
            mrcs.set_image_stack()
            if DEBUG:
                print("======================================")
                print(" make_empty_mrcs ")
                print("--------------------------------------")
                print("  name = %s" % fname)
                print("  dimensions = (%s, %s, %s)" % (mrc_dimensions[0], mrc_dimensions[1], stack_size))
                print("  data type = %s" % dtype)
        return
    
    def write_frames_to_empty_mrcs(self, input_mrcs_fname, input_data):
        """ input_mrcs_fname = str(); file name in working dir of the parent .MRCS to take a subset from
            input_data = list[ nparray, ..., nparray ]; list of raw frame data to write 
        """
        ## open the input mrcs into buffer
        input_mrcs = mrcfile.open(input_mrcs_fname, mode='r+')

        # print(" frames to save = ", chosen_frames)
        for i in range(len(input_data)):
            ## grab the frame data 
            frame_data = input_data[i]
            print(" Writing frame %s to file " % i, frame_data.shape)

            ## sanity check there is a frame expected
            if i in range(0, input_mrcs.data.shape[0]):
                # if DEBUG:
                    # print("Data read from file = (min, max) -> (%s, %s), dtype = %s" % (np.min(frame_data), np.max(frame_data), frame_data.dtype))

                ## need to deal with single frame as a special case since array shape changes format
                if len(input_data) == 1:
                    input_mrcs.data[0:] = frame_data
                else:
                    ## pass the frame data into the next available frame of the output mrcs
                    input_mrcs.data[i] = frame_data
                    # if DEBUG:
                    #     print("Data written to file = (min, max) -> (%s, %s), dtype = %s" % (np.min(output_mrcs.data[i]), np.max(output_mrcs.data[i]), output_mrcs.data[i].dtype))
            else:
                print(" Input frame value requested (%s) not in expected range of .MRCS input file: (%s; [%s, %s])" % (i, input_mrcs_fname, 1, input_mrcs.data.shape[0]))

        input_mrcs.voxel_size = input_mrcs.voxel_size
        input_mrcs.update_header_from_data()
        input_mrcs.update_header_stats()

        input_mrcs.close()
        return

    def write_star_coordinates(self, save_path, save_fname, tomo_name = "", DEBUG = False):
        
        if len(tomo_name) == 0:
            tomostar = os.path.splitext(os.path.basename(self.fname))[0] + ".tomostar"
            tomo_name = os.path.splitext(os.path.basename(self.fname))[0]
        else:
            tomostar = tomo_name + ".tomostar"

        columns = ["rlnCoordinateX", "rlnCoordinateY", "rlnCoordinateZ", "rlnMicrographName", "rlnTomoName" ]
        df = pd.DataFrame(columns=columns)
        ## prepare the coordinates as a dataframe, where columns are the datavalues 
        counter = 0
        for slice in self.coordinates_raw:
            for coord in self.coordinates_raw[slice]:
                counter += 1
                if DEBUG: print(" write_star_coordinates :: slice = %s, coord = %s" % (slice, coord))
                x, y = coord
                z = int(slice)
                df.loc[len(df)] = {
                    "rlnCoordinateX" : x, 
                    "rlnCoordinateY" : y, 
                    "rlnCoordinateZ" : z, 
                    "rlnMicrographName" : tomostar,
                    "rlnTomoName" : tomo_name
                }

        # print(df)
        
        ## write the dataframe using starfile package 
        starfile.write(df, os.path.join(save_path, save_fname))


        print(" Write star file: ")
        print("        star file = ", os.path.join(save_path, save_fname))
        print("    # coordinates = ", counter)
        print("     tomostar str = ", tomostar)

        ## not super efficient, but we can re-write the file to ensure LF line endings if running on Windows
        if os.name == 'nt':
            print("     ... Windows OS detected :: converting star file to LF line endings")
            convert_to_linux_newlines(os.path.join(save_path, save_fname))

        return

    def parse_starfile_df(self, df, DEBUG = True):
        ## clear existing star coordinate data 
        self.coordinates_raw = {}

        if DEBUG: print(" Parse input star dataframe:\n", df )
        ## get the max number of z slices in the data structure 
        max_z = self.z        

        ## check we have the expected rlnColumnNames present 
        expected_columns = {"rlnCoordinateX", "rlnCoordinateY", "rlnCoordinateZ", "rlnMicrographName", "rlnTomoName" }
        if not expected_columns.issubset(df.columns):
            print(" ERROR :: Input star file data lacks expected columns")
            print( expected_columns)

        ## iterate through the dictionary to set the coordinates 
        particle_count = 0
        for index, row in df.iterrows():
            x = int(row['rlnCoordinateX'] )
            y = int(row['rlnCoordinateY'] )
            z = int(row['rlnCoordinateZ'] )
            particle_count += 1
            try:
                tomostar_str = row['rlnMicrographName']
            except:
                print(" WARNING :: Missing rlnMicrographName column was missing, skipping")
                tomostar_str = ""

            try:
                tomo_name_str = row['rlnTomoName']
            except:
                print(" WARNING :: Missing rlnTomoName column was missing, skipping")
                tomo_name_str = ""

            ## check if there already exists a list of coordinates for this given slice 
            if str(z) in self.coordinates_raw:
                self.coordinates_raw[str(z)].append((x, y))    
            ## otherwise initialize the dictionary with the slice 
            else:
                self.coordinates_raw[str(z)] = [(x, y)]

        if DEBUG:
            print(" Imported %s coordinates:" % particle_count)
            counter = 0
            for z in self.coordinates_raw:
                if len(self.coordinates_raw[z]) > 1:
                    counter += 1
                    print("    ", self.coordinates_raw[z][0])
                    if counter == 2:
                        print("    ", self.coordinates_raw[z][0])
                        print("     ...")
                        break 


        ## update the tomostar string
        print( " WIP add parsing of tomostar and tomoName data into mainUI widgets ")         
        return tomostar_str

    def shift_coordinates_by_axis(self, axis, dist):
        # print(" shift coords %s px along %s" % (dist, axis))

        ## shift by z
        if axis == 'z':
            ## since the data structure has string as its keys, we need to build a new dictionary entirely to shift the coordinates up or down
            updated_d = {}

            if dist == 'flip':
                z_max = self.z
                for z_str in self.coordinates_raw:
                    z_int = int(z_str)
                    new_z = z_max - z_int
                    print(" %s -> %s" % (z_int, new_z))
                    updated_d[str(new_z)] = self.coordinates_raw[z_str]

            else:
                for z_str in self.coordinates_raw:
                    z_int = int(z_str)
                    new_z = z_int + dist
                    if 0 > new_z > len(self.coordinates_raw):
                        continue 
                    else:
                        updated_d[str(new_z)] = self.coordinates_raw[z_str]

            self.coordinates_raw = updated_d
        elif axis == 'x':
            ## shift x
            ## x and y data are lists of tuples, so we need to make a fresh list and replace the existing one for each slice 
            for z in self.coordinates_raw:
                new_points = []
                for x,y in self.coordinates_raw[z]:
                    new_coord = (x + dist, y)
                    new_points.append(new_coord)
                self.coordinates_raw[z] = new_points
        elif axis == 'y':
            ## shift y
            for z in self.coordinates_raw:
                new_points = []
                for x,y in self.coordinates_raw[z]:
                    new_coord = (x, y + dist)
                    new_points.append(new_coord)
                self.coordinates_raw[z] = new_points

        return 

    def get_masked_processed_slice(self, slice_index, opacity = 0.7, HIDE_WHITE_MASK = False):
        print(" get_masked_processed_slice")
        ## grab the current processed slice raw data as an array 
        current_img = self.get_processed_slice_unscaled_as_array(slice_index)

        ## grab the slice from the mask array 
        mask_xy = self.binary_mask[slice_index]

        ## prep the black & white versions of the image by shifting negative (black) or positive (white) based on the opacity value then clipping back in grayscale range
        img_black = np.clip(current_img - (255*opacity), 0, 255)
        if not HIDE_WHITE_MASK:
            img_white = np.clip(current_img + (255*opacity), 0, 255)
        else:
            img_white = current_img

        ## cut the images by the mask 
        img_black = (1 - mask_xy) * img_black
        img_white = mask_xy * img_white

        ## merge the two parts of the image 
        masked_arr = img_black + img_white

        masked_arr = resize_image(masked_arr, self.scale_factor)
        return masked_arr

    def edit_binary_mask(self, x, y, z, size, v, depth):
        size_halfwidth = int(size / 2)
        x_max = int(x + size_halfwidth)
        x_min = int(x - size_halfwidth)
        y_max = int(y + size_halfwidth)
        y_min = int(y - size_halfwidth)

        print(" depth = ", depth, " type: ", type(depth))

        depth = abs(depth)

        if depth <= 0:
            self.binary_mask[z, y_min:y_max, x_min:x_max ] = v
        else:
            for i in range(depth + 1):

                if i == 0:
                    # print(" edit binary mask z-plane: ", z)
                    self.binary_mask[z, y_min:y_max, x_min:x_max ] = v
                else:
                    z_above = z + i 
                    z_below = z - i
                    if z_above <= self.z:
                        # print(" edit binary mask z-plane: ", z_above)
                        self.binary_mask[z_above, y_min:y_max, x_min:x_max ] = v
                    if z_below >= 0:
                        # print(" edit binary mask z-plane: ", z_below)
                        self.binary_mask[z_below, y_min:y_max, x_min:x_max ] = v

        return x_min, x_max, y_min, y_max

    def write_mask(self, save_path, VERBOSE = True):
        dtype = self.raw_data.dtype
        with mrcfile.new(save_path, overwrite=True) as mrcs:
            mrcs.set_data(self.binary_mask.astype(dtype))

            if VERBOSE:
                print("======================================")
                print(" write_mask ")
                print("--------------------------------------")
                print("  name = %s" % save_path)
                print("  dimensions = (%s, %s, %s)" % (self.binary_mask.shape[2], self.binary_mask.shape[1], self.binary_mask.shape[0]))
                print("  data type = %s" % dtype)

        return 

    def get_contour_color(self, i):
        print(" Get contour hex code color for contour value: ", i)
        if len(self.contour_data) == 0:
            return "#969696"

        if not str(i) in self.contour_data:
            return "#969696"

        return self.contour_data[str(i)][1]

    def set_contour_color(self, i, input_color):
        print(" Get contour hex code color for contour value: ", i)
        if len(self.contour_data) == 0:
            print(" No contour data to set color with")
            return

        if not str(i) in self.contour_data:
            print(" No contour data for index value of: ", i)
            return 
        
        self.contour_data[str(i)][1] = input_color
        return 

    def write_contour_file(self,output_fpath):
        """
        Contour data is structured as:
            { 
                'contour_#' : [ 
                                [(x,y,z), ...], 'hex_code' 
                              ] 
            }
        The text file needs to be output in a way that is supported by imod point2model with -c option:
            contour_n       x       y       z
            ...

        """
        print(" MrcData :: write_contour_file: ", output_fpath)

        if len(self.contour_data) == 0:
            print("    ... no contour data to write into file. ")
            return 

        ## write the data out with strict Linux line endings
        with open(output_fpath, 'w', newline='\n', encoding='utf-8') as f:
            for c_str in self.contour_data:
                for x,y,z in self.contour_data[c_str][0]:
                    f.write('%s \t %s \t %s \t %s \n' % (c_str, x, y, z))
                    # print('%s \t %s \t %s \t %s' % (c_str, x, y, z))

        return 

#endregion

class MainUI:
    def __init__(self, instance, input_scale, input_lowpass, input_sigma, input_file, input_threads, input_contour_file):
        self.instance = instance
        instance.title("Tiltseries picker")
        # instance.geometry("520x500") ## geometry now set by a function 

        #region CLASS VARIABLES
        self.displayed_widgets = list() ## container for all widgets packed into the main display UI, use this list to update each
        self.display_data = list() ## container for the image objects for each displayed widgets (they must be in the scope to be drawn)
                                   ## in this program, display_data[0] will contain the scaled .jpg-style image; while display_data[1] will contain the display-ready CTF for that image
        self.display_im_arrays = list() ## contains the nparray versions of the image/ctf currently in the display window (for saving jpgs) 
        self.mrc_dimensions = ('x', 'y')
        self.pixel_size = float()
        self.image_name = input_file
        self.scale_factor = input_scale
        self.lowpass_threshold = input_lowpass
        self.sigma_contrast = input_sigma
        self.SHOW_PICKS = tk.BooleanVar(instance, True)
        self.picks_diameter = 250 ## Angstroms, `picks' are clicked particles by the user
        self.picks_color = 'red'
        # self.coordinates = dict() ## list of picked points
        self.SHOW_SCALEBAR = tk.BooleanVar(instance, False)
        self.scalebar_length = 200 ## Angstroms
        self.scalebar_stroke = 5 ## pixels
        self.scalebar_color = 'white'
        self.SHOW_CTF = tk.BooleanVar(instance, False)
        self.slice_index = 0 ## index of the list of known mrc files int he directory to view
        self.working_dir = "."
        self.SPEED_OVER_ACCURACY = tk.BooleanVar(instance, True)
        self.ACTIVE_CONTOUR = 1
        self.SELECT_CONTOUR_LEFT_CLICK = False

        #endregion

        ## MENU BAR LAYOUT
        self.initialize_menubar(instance)

        ## MAIN WINDOW WITH SCROLLBARS
        self.viewport_frame = viewport_frame =  ttk.Frame(instance)


        #region Create widgets 
        right_side_panel_fontsize = 10

        self.iminfo_header = tk.Label(instance, font=("Helvetica, 16"), text="MRC info")
        self.MRC_dimensions_LABEL = tk.Label(instance, font=("Helvetica", right_side_panel_fontsize), text="(%s, %s, %s)" % ('x', 'y', 'z'))
        self.MRC_angpix_LABEL = tk.Label(instance, font=("Helvetica", right_side_panel_fontsize), text="%s Å/px" % '1')
        self.MRC_displayed_angpix_LABEL = tk.Label(instance, font=("Helvetica", right_side_panel_fontsize), text="Display @ %s Å/px" % '2')
        self.separator = ttk.Separator(instance, orient='horizontal')
        self.settings_header = tk.Label(instance, font=("Helvetica, 16"), text="Display")
        self.scale_LABEL = tk.Label(instance, font=("Helvetica", right_side_panel_fontsize), text="Scale factor: ")
        self.scale_ENTRY = tk.Entry(instance, width=4, font=("Helvetica", right_side_panel_fontsize))
        self.lowpass_threshold_LABEL = tk.Label(instance, font=("Helvetica", right_side_panel_fontsize), text="Lowpass: ")
        self.lowpass_threshold_ENTRY = tk.Entry(instance, width=4, font=("Helvetica", right_side_panel_fontsize))
        self.sigma_contrast_LABEL = tk.Label(instance, font=("Helvetica", right_side_panel_fontsize), text="Sigma: ")
        self.sigma_contrast_ENTRY = tk.Entry(instance, width=4, font=("Helvetica", right_side_panel_fontsize))
        self.separator2 = ttk.Separator(instance, orient='horizontal')
        self.optional_header = tk.Label(instance, font=("Helvetica, 16"), text="Contours")
        self.show_picks_TOGGLE = tk.Checkbutton(instance, text='Show contours', variable=self.SHOW_PICKS, onvalue=True, offvalue=False, command=self.toggle_SHOW_PICKS)
        self.picks_diameter_LABEL = tk.Label(instance, font=("Helvetica", right_side_panel_fontsize), text="Diameter (Å): ")
        self.picks_diameter_ENTRY = tk.Entry(instance, width=5, font=("Helvetica", right_side_panel_fontsize))
        self.write_contours_BUTTON = tk.Button(instance, text="Write contours", font=("Helvetica", 8), command = lambda: self.write_contours_file(), width=12)
        self.pick_contour_color_LABEL = tk.Label(instance, font=("Helvetica", right_side_panel_fontsize), text="Color: ")
        self.pick_contour_color_BUTTON = tk.Button(instance, bg="#2E86C1", text="", font=("Helvetica", 8), command = lambda: self.update_contour_color(), width=5)
        self.active_contour_LABEL = tk.Label(instance, font=("Helvetica", right_side_panel_fontsize), text="Active contour: #")
        self.increase_active_contour_BUTTON = tk.Button(instance, text="˄", font=("Helvetica", 10), command = lambda: self.set_active_contour('+'), width=5)
        self.decrease_active_contour_BUTTON = tk.Button(instance, text="˅", font=("Helvetica", 10), command = lambda: self.set_active_contour('-'), width=5)
        self.add_new_contour_BUTTON = tk.Button(instance, text="+", font=("Helvetica", 10), command = lambda: self.add_new_contour(), width=5)
        self.delete_active_contour_BUTTON = tk.Button(instance, text="del", font=("Helvetica", 8), command = lambda: self.remove_contour(), width=5)
        self.select_active_contour_BUTTON = tk.Button(instance, text="Select contour", font=("Helvetica", 8), command = lambda: self.toggle_select_contour(), width=12)
        #endregion 


        #region Pack widgets 
        viewport_frame.grid(row = 1, column = 0, rowspan = 100)

        ## MRC INFO
        current_row = 1
        self.iminfo_header.grid(row = current_row, column = 1, columnspan = 2) #, sticky = (tk.N, tk.W))
        current_row += 1
        self.MRC_dimensions_LABEL.grid(row = current_row, column = 1, columnspan = 2)
        current_row += 1
        self.MRC_angpix_LABEL.grid(row = current_row, column = 1, columnspan = 2)
        current_row += 1
        self.MRC_displayed_angpix_LABEL.grid(row = current_row, column = 1, columnspan = 2)

        ## DISPLAY SETTINGS
        current_row += 1
        self.separator.grid(row=current_row, column =1, columnspan = 2, sticky=tk.EW)
        current_row += 1
        self.settings_header.grid(row = current_row, column = 1, columnspan = 2) #, sticky = (tk.N, tk.W))
        current_row += 1
        self.scale_LABEL.grid(row = current_row, column = 1, sticky = (tk.N, tk.E))
        self.scale_ENTRY.grid(row = current_row, column = 2, sticky = (tk.N, tk.W))
        current_row += 1
        self.lowpass_threshold_LABEL.grid(row = current_row, column = 1, sticky = (tk.N, tk.E))
        self.lowpass_threshold_ENTRY.grid(row = current_row, column = 2, sticky = (tk.N, tk.W))
        current_row += 1
        self.sigma_contrast_LABEL.grid(row = current_row, column = 1, sticky = (tk.N, tk.E))
        self.sigma_contrast_ENTRY.grid(row = current_row, column = 2, sticky = (tk.N, tk.W))

        ## CONTOUR REGION
        current_row += 1
        self.separator2.grid(row=current_row, column =1, columnspan = 2, sticky=tk.EW)
        current_row += 1
        self.optional_header.grid(row = current_row, column = 1, columnspan = 2) #, sticky = (tk.N, tk.W))
        current_row += 1
        self.show_picks_TOGGLE.grid(row = current_row, column = 1, columnspan = 2, sticky = (tk.N, tk.W))
        current_row += 1
        self.picks_diameter_LABEL.grid(row = current_row, column = 1, sticky = (tk.N, tk.E))
        self.picks_diameter_ENTRY.grid(row = current_row, column = 2, sticky = (tk.N, tk.W))
        current_row += 1
        self.pick_contour_color_LABEL.grid(row = current_row, column = 1)
        self.pick_contour_color_BUTTON.grid(row = current_row, column = 2)
        current_row +=1 
        self.active_contour_LABEL.grid(row = current_row, column = 1, columnspan=2)
        current_row += 1
        self.decrease_active_contour_BUTTON.grid(row = current_row, column = 1)
        self.increase_active_contour_BUTTON.grid(row = current_row, column = 2)
        current_row +=1
        self.add_new_contour_BUTTON.grid(row = current_row, column = 1)
        self.delete_active_contour_BUTTON.grid(row = current_row, column = 2)
        current_row += 1
        self.select_active_contour_BUTTON.grid(row = current_row, column = 1, columnspan=2)
        current_row +=1 
        self.write_contours_BUTTON.grid(row = current_row, column = 1, columnspan = 2)

        #endregion 

        scrollable_frame, viewport_canvas = self.initialize_scrollable_window(self.viewport_frame)

        ## LOAD AN INITIAL MRC FILE

        ## Pack the image data into the MrcData object
        self.mrcdata = MrcData(self.image_name, self.scale_factor, self.lowpass_threshold, self.sigma_contrast, input_threads, input_contour_file)
        # self.next_img('none')
        self.load_img()

        ## SET THE SIZE OF THE PROGRAM WINDOW BASED ON THE SIZE OF THE DATA FRAME AND THE SCREEN RESOLUTION
        self.resize_program_to_fit_screen_or_data()

        ## EVENT BINDING
        instance.bind("<Configure>", self.resize) ## Bind manual screen size adjustment to updating the scrollable area

        ## KEYBINDINGS
        self.instance.bind("<F1>", lambda event: self.debugging())
        self.instance.bind('<Left>', lambda event: self.next_img('left'))
        self.instance.bind('<Right>', lambda event: self.next_img('right'))
        self.instance.bind('<Up>', lambda event: self.next_img('left'))
        self.instance.bind('<Down>', lambda event: self.next_img('right'))
        self.instance.bind('<z>', lambda event: self.next_img('left'))
        self.instance.bind('<x>', lambda event: self.next_img('right'))
        self.instance.bind('<Control-KeyRelease-e>', lambda event: self.extract_particles())
        self.instance.bind('<Control-KeyRelease-q>', lambda event: self.quit())

        self.scale_ENTRY.bind('<Control-KeyRelease-a>', lambda event: self.select_all(self.scale_ENTRY))
        self.scale_ENTRY.bind('<Return>', lambda event: self.scale_updated())
        self.scale_ENTRY.bind('<KP_Enter>', lambda event: self.scale_updated())
        self.lowpass_threshold_ENTRY.bind('<Control-KeyRelease-a>', lambda event: self.select_all(self.lowpass_threshold_ENTRY))
        self.lowpass_threshold_ENTRY.bind('<Return>', lambda event: self.lowpass_threshold_updated())
        self.lowpass_threshold_ENTRY.bind('<KP_Enter>', lambda event: self.lowpass_threshold_updated())
        self.sigma_contrast_ENTRY.bind('<Control-KeyRelease-a>', lambda event: self.select_all(self.sigma_contrast_ENTRY))
        self.sigma_contrast_ENTRY.bind('<Return>', lambda event: self.sigma_updated())
        self.sigma_contrast_ENTRY.bind('<KP_Enter>', lambda event: self.sigma_updated())
        self.picks_diameter_ENTRY.bind('<Control-KeyRelease-a>', lambda event: self.select_all(self.picks_diameter_ENTRY))
        self.picks_diameter_ENTRY.bind('<Return>', lambda event: self.pick_diameter_updated())
        self.picks_diameter_ENTRY.bind('<KP_Enter>', lambda event: self.pick_diameter_updated())

        ## button events are bound at the add_canvas function
        # self.instance.bind("<ButtonPress-3>", self.on_right_mouse_press)
        # self.instance.bind("<ButtonRelease-3>", self.on_right_mouse_release)

        return

    def toggle_select_contour(self):
        if self.SELECT_CONTOUR_LEFT_CLICK:
            self.SELECT_CONTOUR_LEFT_CLICK = False
        else:
            self.SELECT_CONTOUR_LEFT_CLICK = True

        self.draw_image_coordinates()
        return 

    def create_gif_animation(self, FORMAT = 'unidirectional'):
        print(" Creating GIF:")

        ## prepare a reasonable output name adjusting for both expected extensions
        if self.mrcdata.fname[-5:].lower() == '.mrcs':
            output_fname =  self.mrcdata.fname[:-5] + ".gif"
        elif self.mrcdata.fname[-4:].lower() == '.mrc':
            output_fname = self.mrcdata.fname[:-4] + ".gif"

        ## reprocess the ImageTk object back to PIL Image format
        frames = []
        for tk_img in self.mrcdata.processed_data:
            pil_img = ImageTk.getimage(tk_img)
            frames.append(pil_img)

        if FORMAT == 'unidirectional':

            frame_one = frames[0]
            frame_one.save(output_fname, format="GIF", append_images=frames, save_all=True, duration=100, loop=0)

        elif FORMAT == 'bidirectional':
            ## deep copy the forward frames, then reverse them
            reversed_frames = copy.deepcopy(frames)
            reversed_frames.reverse()
            ## append reverse direction onto the forward loop 
            for f in reversed_frames:
                frames.append(f)

            frame_one = frames[0]
            frame_one.save(output_fname, format="GIF", append_images=frames, save_all=True, duration=100, loop=0)

        print(" ... complete. Saved as: %s" % output_fname)
        return 

    def write_contours_file(self):
        print(" WIP :: Functionality ongoing ")
        suggested_name = os.path.splitext(os.path.split(self.image_name)[1])[0] + "_CONTOUR.txt"
        filetypes = [("Text","*.txt"),("All Files","*.*")]
        save_path = asksaveasfilename(parent = self.instance, initialfile = "%s" % suggested_name, defaultextension=".star", filetypes=filetypes)        
        self.mrcdata.write_contour_file(save_path)
        
        return 

    def update_contour_color(self):
        # self.mrcdata.extract_particles(self.picks_diameter)
        selected_color = colorchooser.askcolor(title='Choose a color for active contour:')
        # active_colors = 

        selected_rgb, selected_hex = selected_color

        if selected_hex is not None: 
            print(" Update contour color :: ",selected_color, type(selected_color))
            self.mrcdata.set_contour_color(self.ACTIVE_CONTOUR, selected_hex)

        self.load_img()

        return 

    def set_active_contour(self, i):
        contour_data = self.mrcdata.contour_data
        num_contours = len(contour_data)

        if num_contours == 0:
            return 

        if i == "+":
            i = int(self.ACTIVE_CONTOUR) + 1
        elif i == '-':
            i = int(self.ACTIVE_CONTOUR) - 1
        else:
            i = int(i)

        if i < 0:
            i = 0
        elif i > num_contours:
            i = num_contours

        print(" Set active contour : ", i)
        ## check how many contours are cached 

        ## if there exists a contour for the given index, set it as the active one 
        if str(i) in contour_data:
            self.ACTIVE_CONTOUR = i

        self.load_img()

        return 

    def add_new_contour(self):
        new_contour_index = self.mrcdata.create_contour()
        self.ACTIVE_CONTOUR = new_contour_index
        self.load_img()
        return 

    def remove_contour(self):
        nearby_contour = self.mrcdata.delete_contour(self.ACTIVE_CONTOUR)
        self.ACTIVE_CONTOUR = nearby_contour
        self.load_img()
        return 

    def save_jpg(self):
        ## WIP 
        suggested_jpg_fname = os.path.splitext(self.image_name)[0] + ".jpg"

        file_w_path = asksaveasfilename(  parent = self.instance, initialfile = suggested_jpg_fname,
                            defaultextension=".jpg",filetypes=[("All Files","*.*"),("JPEG","*.jpg")])

        save_dir, save_name = os.path.split(str(file_w_path))
        # print("File selected: ", file_name)
        # print("Working directory: ", file_dir)

        if self.SHOW_CTF.get() == True:
            img_to_save = self.display_im_arrays[1]
        else:
            img_to_save = self.display_im_arrays[0]
    
        cv2.imwrite(file_w_path, img_to_save, [cv2.IMWRITE_JPEG_QUALITY, 100])

        ## open the image to draw coordinate picks if activated 
        if self.SHOW_PICKS.get() == True:
            img_to_write = cv2.imread(file_w_path)
            ## box_size is a value given in Angstroms, we need to convert it to pixels
            display_angpix = self.pixel_size / self.scale_factor
            box_width = self.picks_diameter / display_angpix
            box_halfwidth = int(box_width / 2)

            for coordinate in self.coordinates:
                # print("writing coordinate @ =", coordinate)
                cv2.circle(img_to_write, coordinate, box_halfwidth, (0,0,255), 2)
            
            cv2.imwrite(file_w_path, img_to_write, [cv2.IMWRITE_JPEG_QUALITY, 100])

        ## open the image to draw a scalebar if activated 
        if self.SHOW_SCALEBAR.get() == True:
            img_to_write = cv2.imread(file_w_path)
            scalebar_px = int(self.scalebar_length / (self.pixel_size / self.scale_factor))
            scalebar_stroke = self.scalebar_stroke
            indent_x = int(self.display_im_arrays[0].shape[0] * 0.025)
            indent_y = self.display_im_arrays[0].shape[1] - int(self.display_im_arrays[0].shape[1] * 0.025)
            
            cv2.line(img_to_write, (indent_x, indent_y), (indent_x + scalebar_px, indent_y), (255, 255, 255), scalebar_stroke)

            cv2.imwrite(file_w_path, img_to_write, [cv2.IMWRITE_JPEG_QUALITY, 100])

        print(" Saved display to >> %s" % file_w_path)

        return

    def draw_image_coordinates(self, DEBUG = False):
        """ Read a dictionary of pixel coordinates and draw boxes centered at each point
        """
        canvas = self.displayed_widgets[0]

        ## delete any pre-existing coordinates if already drawn
        canvas.delete('coordinate_positions')

        ## check if we are allowed to draw coordinates before proceeding
        if self.SHOW_PICKS.get() == False:
            return

        ## box_size is a value given in Angstroms, we need to convert it to pixels
        display_angpix = self.mrcdata.pixel_size / self.mrcdata.scale_factor
        box_width = self.picks_diameter / display_angpix
        box_halfwidth = int(box_width / 2)

        if len(self.mrcdata.contour_data) > 0:
            for c_str in self.mrcdata.contour_data:
                c_int = int(c_str)
                points = self.mrcdata.contour_data[c_str][0]
                hex_color = self.mrcdata.contour_data[c_str][1]


                # ## set color based on contour value 
                # hue = c_int / len(self.mrcdata.contour_data)
                # r, g, b = colorsys.hsv_to_rgb(hue, 0.75, 0.90)
                # ## Convert 0.0-1.0 floats to a standard Hex code
                # hex_color = f"#{int(r*255):02x}{int(g*255):02x}{int(b*255):02x}"

                ## search the points for those that are on the same z slice 
                for x,y,z in points:
                    x = int(x)
                    y = int(y)
                    z = int(z)
                    # print(" matching point for this slice = ", x, y, z)
                    if self.slice_index == z:
                        
                        ## display this point 
                        ## each coordinate is the center of a box, thus we need to offset by half the width to get the bottom left and top right of the rectangle
                        x0 = int(x * self.mrcdata.scale_factor) - box_halfwidth
                        y0 = int(y * self.mrcdata.scale_factor) - box_halfwidth
                        x1 = int(x * self.mrcdata.scale_factor) + box_halfwidth
                        y1 = int(y * self.mrcdata.scale_factor) + box_halfwidth 
                        # canvas.create_rectangle(x0, y0, x1, y1, outline='red', width=1, tags='coordinate_positions')
                        canvas.create_oval(x0, y0, x1, y1, outline=hex_color, width=2, tags='coordinate_positions')
                        ## also draw a highlight for the currently active contour under editing 
                        if c_int == self.ACTIVE_CONTOUR and self.SELECT_CONTOUR_LEFT_CLICK == False:
                            canvas.create_rectangle(x0, y0, x1, y1, outline=hex_color, width=3, tags='coordinate_positions')



        # if str(self.slice_index) in self.mrcdata.coordinates_raw:
        #     for coordinate in self.mrcdata.coordinates_raw[str(self.slice_index)]:
        #         ## each coordinate is the center of a box, thus we need to offset by half the gif_box_width pixel length to get the bottom left and top right of the rectangle
        #         x0 = int(coordinate[0] * self.mrcdata.scale_factor) - box_halfwidth
        #         y0 = int(coordinate[1] * self.mrcdata.scale_factor) - box_halfwidth
        #         x1 = int(coordinate[0] * self.mrcdata.scale_factor) + box_halfwidth
        #         y1 = int(coordinate[1] * self.mrcdata.scale_factor) + box_halfwidth #y0 - img_box_size # invert direction of box to take into account x0,y0 are at bottom left, not top left
        #         # canvas.create_rectangle(x0, y0, x1, y1, outline='red', width=1, tags='coordinate_positions')
        #         canvas.create_oval(x0, y0, x1, y1, outline=self.picks_color, width=2, tags='coordinate_positions')
        # if DEBUG: print(" %s image coordinates drawn onto canvas" % len(self.coordinates))

        return

    def draw_resolution_ring(self, pixel_coordinate):
        """ Let the user click on an FFT image and draw the corresponding resolution ring
        PARAMETERS
            self = instance of MainUI
            pixel_coordinate = tuple(int(), int()); coordinate of pixel position on the image in question (x, y)
        """
        canvas = self.displayed_widgets[0]
        ## delete any pre-existing resolution ring information
        canvas.delete('ctf_markup')

        ## get the frequency data from the pixel position
        x, y = pixel_coordinate
        displayed_angpix = self.pixel_size / self.scale_factor
        fft_width = canvas.winfo_width()
        fft_height = canvas.winfo_height()
        freq, diff_vector_magnitude = coord2freq(x, y, fft_width, fft_height, displayed_angpix)
        FFT_image_center_coordinate = (int(fft_width / 2), int(fft_height / 2))

        ## use simple logic to place the resolution text on the display in a visible location
        estimated_text_box_size = (60, 20) ## (x, y)
        if pixel_coordinate[0] + estimated_text_box_size[0] > fft_width - 8:
            text_box_x = pixel_coordinate[0] - estimated_text_box_size[0] - 5
        else:
            text_box_x = x
        if pixel_coordinate[1] - estimated_text_box_size[1] < 8 :
            text_box_y = pixel_coordinate[1] + estimated_text_box_size[1] + 8
        else:
            text_box_y = y

        if self.SHOW_CTF.get():
            canvas.create_text(text_box_x + 5, text_box_y - 4, font=("Helvetica", 14), text = "{:.2f}".format(freq) + " Å", fill='red', anchor = tk.SW,  tags='ctf_markup')

            ## draw a guiding line that shows the vector being measured from center of image to the mouse position
            canvas.create_line( FFT_image_center_coordinate, pixel_coordinate, fill='yellow', width=1, tags='ctf_markup') # line goes through the series of points (x0, y0), (x1, y1), … (xn, yn)

            ## draw a guiding circle to indicate the resolution ring being measured
            canvas.create_oval(FFT_image_center_coordinate[0] - int(diff_vector_magnitude), FFT_image_center_coordinate[1] - int(diff_vector_magnitude), FFT_image_center_coordinate[0] + int(diff_vector_magnitude), FFT_image_center_coordinate[1] + int(diff_vector_magnitude), dash = (7,4,2,4 ), width = 2, outline = 'red', tags='ctf_markup') # Creates a circle or an ellipse at the given coordinates. It takes two pairs of coordinates; the top left and bottom right corners of the bounding rectangle for the oval.

        return

    def on_left_mouse_down(self, x, y, DEBUG = False):
        """ Add coordinates to the dictionary at the position of the cursor, then call a redraw.
        """
        # mouse_position = x, y

        # if DEBUG: print(" Add coordinate: x, y =", mouse_position[0], mouse_position[1])
        print(" Left-clicked position: ", x, y)

        if self.SELECT_CONTOUR_LEFT_CLICK:
            ## look for the nearest contour and make that one the active contour
            match = self.mrcdata.get_nearest_contour(x,y, self.slice_index)
            self.ACTIVE_CONTOUR = match
            self.SELECT_CONTOUR_LEFT_CLICK = False
            self.draw_image_coordinates()
            self.update_display_widgets()
            return 

        # self.mrcdata.add_coordinate(self.slice_index, x, y, self.picks_diameter)
        self.mrcdata.add_contour_point(self.ACTIVE_CONTOUR, x, y, self.slice_index)
        self.draw_image_coordinates()

        return

    def on_right_mouse_press(self, event, DEBUG = True):

        self.RIGHT_MOUSE_PRESSED = True

        x, y = event.x, event.y
        print(" Right-clicked position: ", x, y)

        self.mrcdata.remove_contour_point(self.ACTIVE_CONTOUR, self.slice_index)
        self.draw_image_coordinates()
        return 


    def load_file(self):
        """ Permits the system browser to be launched to select an image
            form a directory. Loads the directory and file into their
            respective variables and returns them
        """
        # See: https://stackoverflow.com/questions/9239514/filedialog-tkinter-and-opening-files
        file_w_path = askopenfilename(parent=self.instance, initialdir=".", title='Select file', filetypes=(
                                            # ("All files", "*.*"),
                                            ("MRC/MRCS", "*.mrc *.mrcs"),
                                            (".MRC", "*.mrc"),
                                            (".MRCS", "*.mrcs"),
                                            ))
        if file_w_path:
            try:
                # extract file information from selection
                file_dir, file_name = os.path.split(str(file_w_path))
                print("File selected: ", file_name)
                print("Working directory: ", file_dir)
                self.working_dir = file_dir

                ## Pack the image data into the MrcData object
                self.slice_index = 0
                self.mrcdata = MrcData(self.image_name, self.scale_factor, self.lowpass_threshold, self.sigma_contrast)
                self.load_img()

                ## SET THE SIZE OF THE PROGRAM WINDOW BASED ON THE SIZE OF THE DATA FRAME AND THE SCREEN RESOLUTION
                self.resize_program_to_fit_screen_or_data()

            except:
                showerror("Open Source File", "Failed to read file\n'%s'" % file_w_path)
            return

    def next_img(self, direction, DEBUG = False):
        """ Increments the current image index based on the direction given to the function.
        """
        ## Check if an entry widget has focus, in which case do not run this function
        # print(" %s has focus" % self.instance.focus_get())
        active_widget = self.instance.focus_get()
        if isinstance(active_widget, tk.Entry):
            if DEBUG: print(" Entry widget has focus, do not run next_img function")
            return

        ## adjust the index based on the input type
        if direction == 'right':
            self.slice_index += 1
            # reset index to the first image when going past the last image in the list
            if self.slice_index > self.mrcdata.z-1 :
                self.slice_index = 0
        if direction == 'left':
            self.slice_index -= 1
            # reset index to the last image in the list when going past 0
            if self.slice_index < 0:
                self.slice_index = self.mrcdata.z-1

        if DEBUG: print(" Load next image: %s/%s" % (self.slice_index + 1, self.mrcdata.z))
        self.load_img()

        # ## clear global variables for redraw
        # self.reset_globals()

        # ## load image with index 'n'
        # self.load_img()
        return

    def toggle_SHOW_PICKS(self, DEBUG = False):
        """
        """
        if self.SHOW_PICKS.get() == True:
            if DEBUG: print(" Display picked coordinates")
            ## WIP update the display window
        else:
            if DEBUG: print(" Hide picked coordinates")
            ## WIP reload the regular image
        ## draw image coordinates if necessary
        self.draw_image_coordinates()

        return

    def pick_diameter_updated(self, DEBUG = True):
        user_input = self.picks_diameter_ENTRY.get().strip()
        ## cast the input to an integer value
        try:
            user_input = int(user_input)
        except:
            self.picks_diameter_ENTRY.delete(0, tk.END)
            self.picks_diameter_ENTRY.insert(0,self.picks_diameter)
            print(" Input requires integer values > 0")
        ## check if input is in range
        if user_input >= 0:
            if DEBUG: print("particle pick diameter updated: %s" % user_input )
            self.picks_diameter = user_input
            ## pass focus back to the main instance
            self.instance.focus()

            self.next_img('none') ## WIP: redraw whole canvas probably not necessary... instead redraw only the markup?
        else:
            self.picks_diameter_ENTRY.delete(0, tk.END)
            self.picks_diameter_ENTRY.insert(0,self.picks_diameter)
            print(" Input requires positive integer values")
        return

    def toggle_SHOW_SCALEBAR(self):
        """
        """
        ## reload the image since the toggle has been changed
        self.next_img("none")
        return

    def scale_updated(self, DEBUG = True):
        user_input = self.scale_ENTRY.get().strip()
        ## cast the input to a float value
        try:
            user_input = float(user_input)
        except:
            self.scale_ENTRY.delete(0, tk.END)
            self.scale_ENTRY.insert(0,self.scale_factor)
            print(" Input requires float values [10,0]")
        ## check if input is in range (prevent making it too large!)
        if 11 > user_input > 0:
            if DEBUG: print(" set scale factor to %s" % user_input )
            ## update the scale factor on the instance
            self.scale_factor = user_input
            ## pass the updated scale factor to the mrcdata object to reprocess the series 
            self.mrcdata.resize_images(self.scale_factor)
            ## pass focus back to the main instance
            self.instance.focus()
            self.next_img('none')
            ## reset the size of the main program
            self.resize_program_to_fit_screen_or_data()

        else:
            self.scale_ENTRY.delete(0, tk.END)
            self.scale_ENTRY.insert(0,self.scale_factor)
            print(" Input requires float values [10,0]")
        return

    def lowpass_threshold_updated(self, DEBUG = True):
        user_input = self.lowpass_threshold_ENTRY.get().strip()
        ## cast the input to an integer value
        try:
            user_input = int(user_input)
        except:
            self.lowpass_threshold_ENTRY.delete(0, tk.END)
            self.lowpass_threshold_ENTRY.insert(0,self.lowpass_threshold)
            print(" Input requires integer values >= 0")
        ## check if input is in range
        if user_input >= 0:
            if DEBUG: print(" Lowpass threshold updated: %s Ang" % user_input )
            self.lowpass_threshold = user_input
            ## update the threshold on the mrcdata object 
            self.mrcdata.set_lowpass_threshold(user_input)

            ## pass focus back to the main instance
            self.instance.focus()
            self.next_img('none')
        else:
            self.lowpass_threshold_ENTRY.delete(0, tk.END)
            self.lowpass_threshold_ENTRY.insert(0,self.lowpass_threshold)
            print(" Input requires positive integer values")
        return

    def sigma_updated(self, DEBUG = True):
        user_input = self.sigma_contrast_ENTRY.get().strip()
        ## cast the input to a float value
        try:
            user_input = float(user_input)
        except:
            self.sigma_contrast_ENTRY.delete(0, tk.END)
            self.sigma_contrast_ENTRY.insert(0,self.sigma_contrast)
            print(" Input requires float values >= 0")
        ## check if input is in range
        if user_input > 0:
            if DEBUG: print(" Sigma contrast updated: %s" % user_input )
            self.sigma_contrast = user_input
            self.mrcdata.set_sigma_contrast(user_input)
            ## pass focus back to the main instance
            self.instance.focus()
            self.next_img('none')
        else:
            self.sigma_contrast_ENTRY.delete(0, tk.END)
            self.sigma_contrast_ENTRY.insert(0,self.sigma_contrast)
            print(" Input requires positive float values")

        return

    def load_img(self, DEBUG = False):
        
        self.pixel_size = self.mrcdata.pixel_size
        mrc_im_array = self.mrcdata.processed_data[self.slice_index]

        self.mrc_dimensions = (self.mrcdata.x, self.mrcdata.y)

        ## get the image object from the MrcData object
        im_obj = self.mrcdata.processed_data[self.slice_index]
        ## update the display data on the class
        self.display_data = [ im_obj ]
        ## update the raw np array for saving jpgs 
        # self.display_im_arrays = img_contrasted

        ## initialize a canvas if it doesnt exist yet
        if len(self.displayed_widgets) == 0:
            self.add_canvas(self.scrollable_frame, img_obj = im_obj, row = 0, col = 0, canvas_reference = self.displayed_widgets, img_reference = self.display_data)
        else:
            ## otherwise, just update the display data instead of creating a fresh canvas object
            if DEBUG: print(" redraw existing canvas")
            self.load_img_on_canvas(self.displayed_widgets[0], self.display_data[0])

        ## update label/entry widgets
        self.update_display_widgets()

        ## draw image coordinates if necessary
        self.draw_image_coordinates()

        return

    def debugging(self):
        total_coordinates = 0 
        for z in self.mrcdata.coordinates_raw:
            total_coordinates += len(self.mrcdata.coordinates_raw[z])
        print(" %s coordinates picked: " % total_coordinates)
        for z in self.mrcdata.coordinates_raw:
            print("   >> slice %s coords: %s " % (z, self.mrcdata.coordinates_raw[z]))
        # self.rescale_picked_coordinates(0.25, 0.2)
        # coord2freq(450, 450, self.display_data[0].width(), self.display_data[0].height(), self.pixel_size / self.scale_factor)
        return

    def select_all(self, widget):
        """ This function is useful for binding Ctrl+A with
            selecting all text in an Entry widget
        """
        return widget.select_range(0, tk.END)

    def update_display_widgets(self):
        """ Updates the input widgets on the main GUI to take on the values of the global dictionary.
            Mainly used after loading a new settings file.
        """
        self.instance.title("Tiltseries picker :: " + self.mrcdata.fname)

        self.scale_ENTRY.delete(0, tk.END)
        self.scale_ENTRY.insert(0,self.scale_factor)

        self.lowpass_threshold_ENTRY.delete(0, tk.END)
        self.lowpass_threshold_ENTRY.insert(0,self.lowpass_threshold)

        self.sigma_contrast_ENTRY.delete(0, tk.END)
        self.sigma_contrast_ENTRY.insert(0,self.sigma_contrast)

        self.picks_diameter_ENTRY.delete(0, tk.END)
        self.picks_diameter_ENTRY.insert(0,self.picks_diameter)

        self.MRC_dimensions_LABEL['text'] = "(%s, %s, %s)" % (self.mrcdata.x, self.mrcdata.y, self.slice_index)
        self.MRC_angpix_LABEL['text'] = "%s Å/px" % (self.pixel_size)
        self.MRC_displayed_angpix_LABEL['text'] = "Display @ %0.2f Å/px" % (self.pixel_size / self.scale_factor)

        # self.extract_LABEL['text'] = "%s px" % (int(self.picks_diameter / self.pixel_size) - 1)

        self.active_contour_LABEL['text'] = "Active contour: # %s" % int(self.ACTIVE_CONTOUR)
        self.pick_contour_color_BUTTON.config(bg=self.mrcdata.get_contour_color(self.ACTIVE_CONTOUR))


        return

    def initialize_scrollable_window(self, viewport_frame):
        self.viewport_canvas = viewport_canvas = tk.Canvas(viewport_frame)
        self.viewport_scrollbar_y = viewport_scrollbar_y = ttk.Scrollbar(viewport_frame, orient="vertical", command=viewport_canvas.yview)
        self.viewport_scrollbar_x = viewport_scrollbar_x = ttk.Scrollbar(viewport_frame, orient="horizontal", command=viewport_canvas.xview)
        self.scrollable_frame = scrollable_frame = ttk.Frame(viewport_canvas)
        self.scrollable_frame.bind("<Configure>", lambda e: viewport_canvas.configure(scrollregion=viewport_canvas.bbox("all")))

        viewport_canvas.create_window((0, 0), window=self.scrollable_frame, anchor="nw")
        self.viewport_canvas.configure(yscrollcommand=viewport_scrollbar_y.set, xscrollcommand=viewport_scrollbar_x.set)

        # viewport_frame.grid(row = 1, column = 0)
        # viewport_frame.pack()
        viewport_scrollbar_y.pack(side="right", fill="y")
        viewport_scrollbar_x.pack(side="bottom", fill="x")
        viewport_canvas.pack()#fill="both", expand= True)#(side="left", fill="both", expand=True)


        return scrollable_frame, viewport_canvas

    def initialize_menubar(self, parent):
        """ Create the top menu bar dropdown menus
        """
        ## initialize the top menu bar
        menubar = tk.Menu(parent)
        parent.config(menu=menubar)
        ## dropdown menu --> File
        dropdown_file = tk.Menu(menubar)
        menubar.add_cascade(label="File", menu = dropdown_file)
        dropdown_file.add_command(label="Open .mrc", command=self.load_file)
        dropdown_file.add_command(label="Save .gif animation (unidirectional)", command=lambda: self.create_gif_animation(FORMAT = 'unidirectional'))
        dropdown_file.add_command(label="Save .gif animation (bidirectional)", command=lambda: self.create_gif_animation(FORMAT = 'bidirectional'))
        # dropdown_file.add_command(label="Save .jpg", command=self.save_jpg)
        dropdown_file.add_command(label="Exit", command=self.quit)
        # ## dropdown menu --> Options
        # dropdown_options = tk.Menu(menubar)
        # menubar.add_cascade(label="Options", menu = dropdown_options)
        return

    def resize(self, event):
        """ Sort through event callbacks and detect if the main UI window has been adjusted manually.
            If so, resize the viewport canvas to fit comfortably within the new dimensions.
        """
        ## find the identity of the widget passing in the event data
        widget = event.widget

        ## if the wiget is the main instance, then use its pixel dimensions to adjust the main canvas viewport window
        if widget == self.instance:

            # if DEBUG:
            #     print(" MainUI dimensions adjusted (%s, %s), resize viewport UI" % (event.height, event.width))

            ## determine offsets to comfortably fit the scrollbar on the right side of the main window
            # h = event.height - 5
            h = event.height - 50#- 18
            w = event.width - 30
            self.viewport_canvas.config(width=w - 140, height=h) ## add width to pad in the right-side panel
        return

    def determine_program_dimensions(self, data_frame, DEBUG = False):
        """ Use the screen size and data frame sizes to determine the best dimensions for the main UI.
        PARAMETERS
            data_frame = ttk.Frame object that holds the main display objects in the primary UI window
        """
        ## get the pixel size of the main data window under control of the scrollbars
        data_x, data_y = data_frame.winfo_width(), data_frame.winfo_height()
        ## get the resolution of the monitor
        screen_x = self.instance.winfo_screenwidth()
        screen_y = self.instance.winfo_screenheight()

        if DEBUG:
            print(" Data window dimensions = (%s, %s); Screen resolution = (%s, %s)" % (data_x, data_y, screen_x, screen_y))

        if data_x > screen_x:
            w = screen_x - 150
        else:
            w = data_x + 150
        
        if data_y > screen_y:
            h = screen_y - 250
        else:
            h = data_y + 30


        ## make a minimim dimension size  
        if w < 430:
            w = 430
        if h < 480:
            h = 480

        return w, h

    def canvas_callback(self, event, DEBUG = True):
        """ Tie events for specific canvases by adding this callback
        """
        if DEBUG: print (" Clicked ", event.widget, "at", event.x, event.y)

        print(event, type(event))
        for canvas_obj in self.displayed_widgets:
            if event.widget == canvas_obj:
                # print("MATCH = ", canvas_obj)
                # self.toggle_canvas(canvas_obj)
                if event.num == 1:
                    self.on_left_mouse_down(event.x, event.y)
                elif event.num == 3: 
                    self.on_right_mouse_press(event)
        return

    def add_canvas(self, parent, img_obj = None, row = 0, col = 0, canvas_reference = [], img_reference = []):
        """ Dynamically add canvases to the main display UI
        """
        ## prepare the tk.Canvas object
        c = tk.Canvas(parent, width = 150, height = 150, background="gray")

        if img_obj is not None:
            ## add the object to the scope of the class by making it a reference to a variable
            img_reference.append(img_obj)
            self.load_img_on_canvas(c, img_obj)
        ## add a on-click callback
        c.bind("<ButtonPress-1>", self.canvas_callback)
        c.bind("<ButtonPress-3>", self.canvas_callback)
        # c.bind("<ButtonRelease-3>", self.canvas_callback)
        ## pack the widget into the data parent frame
        c.grid(row = row, column = col)

        ## add the canvas to the reference variable for the main UI
        canvas_reference.append(c)
        return

    def destroy_active_canvases(self):
        ## clear the canvas objects in memory
        for canvas_obj in self.displayed_widgets:
            # print(canvas_obj, img_obj)
            # canvas_obj.grid_remove()
            canvas_obj.destroy()

        ## clear the placeholder variable for these objects on the root object
        self.displayed_widgets = []
        return

    def resize_program_to_fit_screen_or_data(self):
        """ Update the widget displaying the data and check the best default screen size for the main UI, then adjust to that size
        """
        self.scrollable_frame.update() ## update the frame holding the data
        w, h = self.determine_program_dimensions(self.scrollable_frame) ## use the frame data & screen resolution to find a reasonable program size
        self.instance.geometry("%sx%s" % (w + 24, h + 24)) ## set the main program size using the updated values
        return

    def quit(self, DEBUG = False):
        if DEBUG:
            print(" CLOSING PROGRAM")
        sys.exit()

    def load_img_on_canvas(self, canvas, img_obj):
        """ PARAMETERS
                self = instance of class
                canvas = tk.Canvas object belonging to self
                img_obj = ImageTk.PhotoImage object belonging to self
        """
        ## place the image object onto the canvas
        # canvas.create_image(0, 0, anchor=tk.NW, image = img_obj)
        x,y = img_obj.width(), img_obj.height()

        canvas.delete('all')
        canvas.create_image(int(x/2) + 1, int(y/2) + 1, image = img_obj)
        ## resize canvas to match new image
        canvas.config(width=x - 1, height=y - 1)
        return


##########################
### RUN BLOCK
##########################
if __name__ == '__main__':

    input_scale, input_lowpass, input_sigma, input_file, threads, contour_file = parse_cmdline(sys.argv)

    usage()

    root = tk.Tk()
    app = MainUI(root, input_scale, input_lowpass, input_sigma, input_file, threads, contour_file)
    root.mainloop()
